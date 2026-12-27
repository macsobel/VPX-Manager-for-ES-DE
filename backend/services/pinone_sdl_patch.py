"""PinOne SDL patch tool (temporary stopgap).

VPX's bundled SDL3 rejects the Cleveland Software Design PinOne
Ultra and original PinOne pinball controllers on macOS: the boards'
HID usage profile does not match the standard gamepad profile SDL's
Apple IOHID joystick driver insists on, so the board never
enumerates and its buttons, plunger and nudge sensor are invisible
to VPX. Generic DragonRise USB encoder boards hit the same class of
rejection.
Upstream report: https://github.com/vpinball/vpinball/issues/4658

The fix is six small instruction patches inside SDL's Darwin IOHID
joystick code in ``Contents/Frameworks/libSDL3.0.dylib`` (15 bytes
total): two MFi-hint defaults flipped, three device-rejection
branches NOPed, and the HID element usage-page floor lowered from
Consumer (12) to Button (9). After patching, the library is ad hoc
re-signed (``codesign --force --sign -``), which is mandatory on
Apple Silicon.

This tool is deliberately conservative, because it edits the user's
VPX app bundle:

- **macOS only.** The defect and the patch are specific to the
  macOS VPX build's SDL library.
- **Device gate.** The patch is offered only when a PinOne Ultra
  (USB VID 0x39F5, PID 0x9200-0x92FF — the range libdof reserves
  for PinOne boards, covering standard and XInput modes), an
  original PinOne (VID 0x0E8F, PID 0x9200-0x92FF — CSD's docs show
  PIDs 0x9206 and 0x9207 under this VID; the full 0x92xx range is
  accepted, mirroring the Ultra range) or a DragonRise encoder
  (VID 0x0079, PID 0x0006) is actually plugged in. There is no way
  to force it from the UI.
- **Hash gate.** Only a library whose SHA-256 matches a known
  stock (or known patched) build in :data:`PATCH_SETS` is touched.
  Anything else is refused with an explanation — a patched library
  from a different SDL version than the one VPX ships is worse
  than no patch.
- **Backup first.** The stock library is copied to
  ``libSDL3.0.dylib.pinone-sdl-backup`` beside it before patching,
  and the Restore action puts it back (the backup keeps its
  original signature, so no re-sign is needed on restore).
- **Verified.** The patched bytes are hash-verified before the
  library is swapped in, and the six patch sites are re-verified
  after re-signing; the final installed hash is reported.
- **VPX closed.** Nothing is written while VPX is running — the
  apply/restore actions defer with a clear message instead.

Public functions accept test seams as keyword overrides: ``app``
(the VPX .app bundle or a path inside it), ``os_name``, ``runner``
(a callable ``runner(argv) -> (returncode, stdout, stderr)`` used
for both ``system_profiler`` and ``codesign``), and ``vpx_running``
(a bool or zero-arg callable replacing the process check).

Pure stdlib.
"""

import hashlib
import json
import logging
import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from backend.core.config import config as _app_config
from backend.services import vpmu_setup

logger = logging.getLogger(__name__)

__all__ = [
    "PATCH_SETS",
    "BACKUP_NAME",
    "LIBRARY_REL_PATH",
    "detect_devices",
    "parse_usb_devices",
    "patch_status",
    "apply_patch",
    "restore_backup",
]

LIBRARY_REL_PATH = Path("Contents") / "Frameworks" / "libSDL3.0.dylib"
BACKUP_NAME = "libSDL3.0.dylib.pinone-sdl-backup"

ISSUE_URL = "https://github.com/vpinball/vpinball/issues/4658"

# ── Known patch sets ────────────────────────────────────────────────
# Each set: the stock library's size + SHA-256, the SHA-256 after the
# six byte patches (before re-signing), optional signature-independent
# Mach-O unsigned payload hashes (everything before LC_CODE_SIGNATURE,
# so re-signed copies from newer VPX RCs with identical SDL code match
# automatically), and the sites as (file offset, stock bytes, patched
# bytes). Derived and verified byte-for-byte against the libraries VPX
# 10.9 (SDL 3.4.22) and the previous build (SDL 3.4.20) shipped;
# exactly 15 bytes differ, all inside the six sites.

_NOP = bytes.fromhex("1f2003d5")


def _sites(offsets):
    o1, o2, o3, o4, o5, o6 = offsets
    return (
        # IOS_SupportedHIDDevice / IOS_JoystickInit: MOV W1,#1 -> #0
        (o1, bytes.fromhex("21008052"), bytes.fromhex("01008052")),
        (o2, bytes.fromhex("21008052"), bytes.fromhex("01008052")),
        # JoystickDeviceWasAddedCallback: three rejection branches -> NOP
        (o3, bytes.fromhex("410f0054"), _NOP),
        (o4, bytes.fromhex("e80d0054"), _NOP),
        (o5, bytes.fromhex("400d0054"), _NOP),
        # AddHIDElement: CMP W21,#12 -> CMP W21,#9
        (o6, bytes.fromhex("bf320071"), bytes.fromhex("bf260071")),
    )


PATCH_SETS = {
    "3.4.22": {
        "size": 2871984,
        "stock_sha256": "38586926db530fe00468385d34d83b1b25fc0056ae8e999b5360db5529d24cac",
        "patched_sha256": "0f7713eb0bbba42fbaaea0b467f8aa839a32ffdb18c42739287dae9676d6761e",
        "unsigned_stock_sha256": "53a1c31073ed6a4b0f2f742207c4a84f2c6492e7fd3f52fdaa5841e6398e8906",
        "unsigned_patched_sha256": "7bf2ddc9be8710b75481790d1683e0374797a10b0d5f9608e42392382ce7dc2c",
        "sites": _sites((0x165CF4, 0x1663DC, 0x16A714, 0x16A740, 0x16A754, 0x16AD3C)),
    },
    "3.4.20": {
        "size": 2838544,
        "stock_sha256": "1704b9f6a6d1c5f7d5f53d5d755e8f694aaa3d5ad6ee814d05fecd05e90aded1",
        # The 3.4.20 patched library on record was re-signed before
        # its hash was taken, so there is no pre-signing patched
        # hash for this set; verification falls back to the six
        # patch sites (see _patched_state).
        "patched_sha256": None,
        "sites": _sites((0x164FA4, 0x16568C, 0x1699B0, 0x1699DC, 0x1699F0, 0x169FD8)),
    },
}


# ── Device detection ────────────────────────────────────────────────

PINONE_VENDOR_ID = 0x39F5
PINONE_PRODUCT_IDS = range(0x9200, 0x9300)  # 0x9200-0x92FF inclusive
PINONE_ORIGINAL_VENDOR_ID = 0x0E8F
PINONE_ORIGINAL_PRODUCT_IDS = range(0x9200, 0x9300)  # 0x9200-0x92FF inclusive
DRAGONRISE_VENDOR_ID = 0x0079
DRAGONRISE_PRODUCT_ID = 0x0006

_HEX_RE = re.compile(r"0x[0-9a-fA-F]+")


def _hex_id(value):
    """First 0x… token in a system_profiler id field, as an int."""
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        m = _HEX_RE.search(value)
        if m:
            try:
                return int(m.group(0), 16)
            except ValueError:
                return None
    return None


def _extract_device_from_node(node):
    """Return {"name", "vendor_id", "product_id"} for a USB dict node, or None."""
    vid = None
    for key in ("vendor_id", "idVendor", "USBDeviceVendorID"):
        if key in node:
            vid = _hex_id(node.get(key))
            if vid is not None:
                break
    if vid is None:
        return None
    pid = None
    for key in ("product_id", "idProduct", "USBDeviceProductID"):
        if key in node:
            pid = _hex_id(node.get(key))
            if pid is not None:
                break
    name = ""
    for key in ("_name", "USB Product Name", "kUSBProductString", "IORegistryEntryName"):
        val = node.get(key)
        if val:
            name = str(val)
            break
    return {"name": name, "vendor_id": vid, "product_id": pid}


def _walk_usb_tree(data):
    devices = []

    def walk(node):
        if isinstance(node, dict):
            dev = _extract_device_from_node(node)
            if dev is not None:
                devices.append(dev)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return devices


def parse_usb_devices(json_text):
    """Flatten ``system_profiler SPUSB[Host]DataType -json`` output.

    Returns a list of ``{"name", "vendor_id", "product_id"}`` for
    every node in the (nested hub) tree that carries a vendor id.
    """
    try:
        data = json.loads(json_text)
    except (ValueError, TypeError):
        return []
    return _walk_usb_tree(data)


def parse_ioreg_usb_devices(plist_text):
    """Flatten ``ioreg -r -c IOUSBHostDevice -a`` XML plist output."""
    if not plist_text:
        return []
    try:
        raw = plist_text.encode("utf-8") if isinstance(plist_text, str) else plist_text
        data = plistlib.loads(raw)
    except Exception:
        return []
    return _walk_usb_tree(data)


def _default_runner(argv):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True)
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError as exc:
        # Finder-launched macOS .app bundles can have a minimal PATH;
        # retry /usr/sbin for system_profiler / ioreg.
        if argv and "/" not in argv[0]:
            candidate = os.path.join("/usr/sbin", argv[0])
            if os.path.isfile(candidate):
                try:
                    proc = subprocess.run([candidate, *argv[1:]], capture_output=True, text=True)
                    return proc.returncode, proc.stdout, proc.stderr
                except OSError as inner:
                    return 127, "", str(inner)
        return 127, "", str(exc)
    except OSError as exc:
        return 127, "", str(exc)


def detect_devices(runner=None, os_name=None):
    """Look for a PinOne Ultra / original PinOne / DragonRise on USB.

    Returns ``{"pinone": bool, "dragonrise": bool, "found": [names],
    "devices": [...]}``. On macOS, tries ``system_profiler SPUSBDataType``
    (macOS <= 15), then ``SPUSBHostDataType`` (macOS 26/27 Tahoe+, where
    ``SPUSBDataType`` returns empty), and finally ``ioreg -r -c
    IOUSBHostDevice -a``. On other platforms (or any failure) both flags
    are False.
    """
    result = {"pinone": False, "dragonrise": False, "found": [], "devices": []}
    if vpmu_setup._norm_os(os_name) != "Darwin":
        return result
    runner = runner or _default_runner

    devices = []
    for dtype in ("SPUSBDataType", "SPUSBHostDataType"):
        rc, stdout, _stderr = runner(["system_profiler", dtype, "-json"])
        if rc == 0 and stdout:
            devices = parse_usb_devices(stdout)
            if devices:
                break
    if not devices:
        rc, stdout, _stderr = runner(["ioreg", "-r", "-c", "IOUSBHostDevice", "-a"])
        if rc == 0 and stdout:
            devices = parse_ioreg_usb_devices(stdout)

    for dev in devices:
        result["devices"].append(dev)
        if dev["vendor_id"] == PINONE_VENDOR_ID and dev["product_id"] in PINONE_PRODUCT_IDS:
            result["pinone"] = True
            result["found"].append(dev["name"] or "PinOne Ultra")
        elif (
            dev["vendor_id"] == PINONE_ORIGINAL_VENDOR_ID
            and dev["product_id"] in PINONE_ORIGINAL_PRODUCT_IDS
        ):
            result["pinone"] = True
            result["found"].append(dev["name"] or "PinOne")
        elif (
            dev["vendor_id"] == DRAGONRISE_VENDOR_ID
            and dev["product_id"] == DRAGONRISE_PRODUCT_ID
        ):
            result["dragonrise"] = True
            result["found"].append(dev["name"] or "DragonRise USB encoder")
    return result


# ── App / library resolution ────────────────────────────────────────


def _bundle_root(path):
    """The .app bundle root for a bundle path or a path inside one."""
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


def _resolve_app(overrides):
    app = overrides.get("app")
    if app:
        return _bundle_root(app)
    configured = _bundle_root(getattr(_app_config, "vpx_standalone_app_path", None))
    if configured is not None and configured.is_dir():
        return configured
    return vpmu_setup.find_vpx_app(os_name=overrides.get("os_name"))


def _library_path(app):
    if app is None:
        return None
    return Path(app) / LIBRARY_REL_PATH


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _sites_match(data, patch_set, patched):
    """True when all six sites hold the stock (or patched) bytes."""
    for offset, stock, patched_bytes in patch_set["sites"]:
        expected = patched_bytes if patched else stock
        if data[offset : offset + len(expected)] != expected:
            return False
    return True


_MH_MAGIC_64 = 0xFEEDFACF
_LC_CODE_SIGNATURE = 0x1D


def _macho_unsigned_payload(data):
    """Return the Mach-O 64-bit bytes before LC_CODE_SIGNATURE, or None.

    VPX CI re-signs libSDL3.0.dylib on every build, changing only the
    LC_CODE_SIGNATURE blob at the tail of the file. Hashing everything
    before ``dataoff`` verifies every byte of code, data, and linkedit
    metadata while ignoring the build's code signature.
    """
    if len(data) < 32:
        return None
    magic, _cpu, _sub, _ft, ncmds, sizeofcmds, _flags, _res = struct.unpack_from(
        "<IIIIIIII", data, 0
    )
    if magic != _MH_MAGIC_64:
        return None
    end_cmds = 32 + sizeofcmds
    if end_cmds > len(data):
        return None
    off = 32
    for _ in range(ncmds):
        if off + 8 > end_cmds:
            return None
        cmd, cmdsize = struct.unpack_from("<II", data, off)
        if cmdsize < 8 or off + cmdsize > end_cmds:
            return None
        if cmd == _LC_CODE_SIGNATURE:
            if cmdsize < 16:
                return None
            dataoff, datasize = struct.unpack_from("<II", data, off + 8)
            if dataoff == 0 or dataoff + datasize > len(data):
                return None
            return data[:dataoff]
        off += cmdsize
    return None


def _identify(data):
    """Classify library bytes against the known patch sets.

    Returns ``(state, sdl_version)`` where state is one of
    ``"patched"``, ``"stock_supported"`` or ``"unknown"``.
    Identification checks whole-file SHA-256 first, then the Mach-O
    unsigned payload SHA-256 (everything before LC_CODE_SIGNATURE, so
    re-signed copies from newer VPX builds carrying the exact same SDL
    code are recognized), and finally the six patched code sites (for
    libraries ad hoc re-signed after patching).
    """
    digest = _sha256(data)
    for version, patch_set in PATCH_SETS.items():
        if digest == patch_set["stock_sha256"] and len(data) == patch_set["size"]:
            return "stock_supported", version
        if patch_set["patched_sha256"] and digest == patch_set["patched_sha256"]:
            return "patched", version
    unsigned = _macho_unsigned_payload(data)
    if unsigned is not None:
        unsigned_digest = _sha256(unsigned)
        for version, patch_set in PATCH_SETS.items():
            last_site_end = max(o + len(p) for o, _s, p in patch_set["sites"])
            if len(data) <= last_site_end:
                continue
            if (
                patch_set.get("unsigned_stock_sha256") == unsigned_digest
                and _sites_match(data, patch_set, patched=False)
            ):
                return "stock_supported", version
            if (
                patch_set.get("unsigned_patched_sha256") == unsigned_digest
                and _sites_match(data, patch_set, patched=True)
            ):
                return "patched", version
    # Site-based patched check: re-signing rewrites (and can resize)
    # the signature area, so no whole-file size is required here —
    # 24 specific bytes at six exact offsets cannot match by chance.
    for version, patch_set in PATCH_SETS.items():
        last_site_end = max(o + len(p) for o, _s, p in patch_set["sites"])
        if len(data) > last_site_end and _sites_match(data, patch_set, patched=True):
            return "patched", version
    return "unknown", None


def _vpx_running(overrides):
    seam = overrides.get("vpx_running")
    if callable(seam):
        return bool(seam())
    if seam is not None:
        return bool(seam)
    return vpmu_setup.vpx_running()


# ── Status ──────────────────────────────────────────────────────────


def patch_status(**overrides):
    """Full status snapshot for the Tools page card (never raises)."""
    os_name = overrides.get("os_name")
    status = {
        "platform_supported": vpmu_setup._norm_os(os_name) == "Darwin",
        # Explicit applicability for the frontend: off macOS the tool is
        # "not_applicable" and the Tools page does not render the card
        # at all. (Apply/restore refuse off-macOS regardless of the UI.)
        "state": "ok",
        "app_found": False,
        "app_path": None,
        "library_found": False,
        "library_state": "missing",
        "sdl_version": None,
        "library_sha256": None,
        "devices": {"pinone": False, "dragonrise": False, "found": []},
        "device_found": False,
        "backup_available": False,
        "vpx_running": False,
        "can_apply": False,
        "message": "",
    }
    if not status["platform_supported"]:
        status["state"] = "not_applicable"
    try:
        status["vpx_running"] = _vpx_running(overrides)
        devices = detect_devices(
            runner=overrides.get("runner"), os_name=os_name
        )
        status["devices"] = {
            "pinone": devices["pinone"],
            "dragonrise": devices["dragonrise"],
            "found": devices["found"],
        }
        status["device_found"] = devices["pinone"] or devices["dragonrise"]

        app = _resolve_app(overrides)
        if app is not None:
            status["app_path"] = str(app)
            status["app_found"] = Path(app).is_dir()
        library = _library_path(app)
        if library is not None and library.is_file():
            status["library_found"] = True
            data = library.read_bytes()
            status["library_sha256"] = _sha256(data)
            state, version = _identify(data)
            status["library_state"] = state
            status["sdl_version"] = version
            backup = library.parent / BACKUP_NAME
            status["backup_available"] = backup.is_file()

        status["message"] = _status_message(status)
        status["can_apply"] = (
            status["platform_supported"]
            and status["library_state"] == "stock_supported"
            and status["device_found"]
            and not status["vpx_running"]
        )
    except Exception as exc:  # the card must always render something
        logger.warning("pinone sdl patch status failed: %s", exc)
        status["message"] = f"Could not check the SDL patch status: {exc}"
    return status


def _status_message(status):
    if not status["platform_supported"]:
        return (
            "This patch is only needed on macOS, where VPX's bundled SDL "
            "rejects these controllers."
        )
    if not status["app_found"]:
        return "Visual Pinball X was not found, so there is no SDL library to patch."
    if not status["library_found"]:
        return "The SDL library (Contents/Frameworks/libSDL3.0.dylib) was not found in the VPX app."
    if status["library_state"] == "patched":
        return (
            f"The SDL library (SDL {status['sdl_version']}) is already patched — "
            "PinOne Ultra, original PinOne and DragonRise controllers can be "
            "used with VPX."
        )
    if status["library_state"] == "unknown":
        return (
            "This VPX build's SDL library is not a version this tool knows "
            "how to patch, so nothing was changed. A future VPX or SDL "
            "release may already accept these controllers — test the stock "
            "library first."
        )
    # stock_supported
    if not status["device_found"]:
        return (
            "No PinOne Ultra, original PinOne or DragonRise USB encoder was "
            "found plugged in. The patch is only offered when one of those "
            "controllers is connected, so it can't be applied to a machine "
            "that doesn't use one."
        )
    if status["vpx_running"]:
        return (
            "Visual Pinball X is running. Quit VPX before applying the "
            "patch — its app bundle can't be changed safely while it runs."
        )
    return (
        f"Ready to patch: this VPX build ships SDL {status['sdl_version']}, "
        "a supported stock library, and a supported controller is connected."
    )


# ── Apply / restore ─────────────────────────────────────────────────


def _refusal(message, **extra):
    result = {"success": False, "error": message}
    result.update(extra)
    return result


def _replace_file(path, data, stat_from=None):
    """Write ``data`` over ``path`` atomically, keeping its mode."""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            shutil.copystat(stat_from if stat_from is not None else path, tmp_name)
        except OSError:
            pass
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def apply_patch(**overrides):
    """Apply the six SDL patches to the VPX app bundle's library.

    Refuses (``{"success": False, "error": ...}``) unless every gate
    passes: macOS, supported stock library (hash-identified),
    supported controller connected, VPX not running. On success the
    stock library is backed up beside the patched one, the patched
    bytes are verified before and after the ad hoc re-sign, and the
    result carries the final installed hash.
    """
    if vpmu_setup._norm_os(overrides.get("os_name")) != "Darwin":
        return _refusal("This patch only applies to the macOS build of VPX.")
    if _vpx_running(overrides):
        return _refusal(
            "Visual Pinball X is running. Quit VPX, then apply the patch.",
            deferred=True,
        )
    devices = detect_devices(runner=overrides.get("runner"), os_name=overrides.get("os_name"))
    if not (devices["pinone"] or devices["dragonrise"]):
        return _refusal(
            "No PinOne Ultra, original PinOne or DragonRise USB encoder was "
            "found plugged in. The patch is only applied to machines that "
            "use one of these controllers."
        )
    app = _resolve_app(overrides)
    library = _library_path(app)
    if library is None or not library.is_file():
        return _refusal("The SDL library was not found in the VPX app bundle.")

    try:
        data = library.read_bytes()
    except OSError as exc:
        return _refusal(f"Could not read the SDL library: {exc}")
    state, version = _identify(data)
    if state == "patched":
        return _refusal(
            f"The SDL library (SDL {version}) is already patched.", already_patched=True
        )
    if state != "stock_supported":
        return _refusal(
            "This SDL library is not a known stock build, so it was left "
            "untouched. The patch is only applied to an unmodified library "
            "from a supported VPX build."
        )
    patch_set = PATCH_SETS[version]
    if not _sites_match(data, patch_set, patched=False):
        return _refusal("The library's patch sites do not match the expected stock bytes.")

    backup = library.parent / BACKUP_NAME
    try:
        if backup.is_file():
            backup_bytes = backup.read_bytes()
            backup_state, backup_version = _identify(backup_bytes)
            if backup_state != "stock_supported":
                return _refusal(
                    "A backup from an earlier patch is present but is not a "
                    "recognizable stock library, so nothing was changed. "
                    f"Review {backup.name} manually before continuing."
                )
            if backup_version != version or _sha256(backup_bytes) != _sha256(data):
                _replace_file(backup, data, stat_from=library)
        else:
            _replace_file(backup, data, stat_from=library)
    except OSError as exc:
        return _refusal(
            f"Could not back up the stock SDL library, so nothing was changed: {exc}"
        )

    patched = bytearray(data)
    for offset, _stock, patched_bytes in patch_set["sites"]:
        patched[offset : offset + len(patched_bytes)] = patched_bytes
    patched = bytes(patched)
    unsigned_patched = _macho_unsigned_payload(patched)
    if unsigned_patched is not None and patch_set.get("unsigned_patched_sha256"):
        if _sha256(unsigned_patched) != patch_set["unsigned_patched_sha256"]:
            return _refusal("The patched library failed verification, so nothing was changed.")
    elif (
        patch_set["patched_sha256"]
        and _sha256(data) == patch_set["stock_sha256"]
        and _sha256(patched) != patch_set["patched_sha256"]
    ):
        return _refusal("The patched library failed verification, so nothing was changed.")
    if not _sites_match(patched, patch_set, patched=True):
        return _refusal("The patched library failed verification, so nothing was changed.")

    try:
        _replace_file(library, patched)
    except OSError as exc:
        return _refusal(f"Could not write the patched SDL library: {exc}")

    runner = overrides.get("runner") or _default_runner
    rc, _out, err = runner(["codesign", "--force", "--sign", "-", str(library)])
    if rc != 0:
        # Roll the stock library back rather than leave an unsigned one.
        try:
            _replace_file(library, data)
        except OSError:
            pass
        return _refusal(
            "Re-signing the patched library failed, so the stock library "
            f"was restored. codesign said: {err.strip() or 'unknown error'}"
        )

    try:
        installed = library.read_bytes()
    except OSError as exc:
        return _refusal(f"Could not verify the installed SDL library: {exc}")
    if not _sites_match(installed, patch_set, patched=True):
        return _refusal(
            "The installed library failed post-signing verification. "
            "Use Restore to put the stock library back."
        )
    return {
        "success": True,
        "sdl_version": version,
        "library_sha256": _sha256(installed),
        "backup": str(backup),
        "message": (
            f"SDL {version} patched and re-signed. Restart VPX and the "
            "controller should appear in its input settings."
        ),
    }


def restore_backup(**overrides):
    """Put the backed-up stock SDL library back into the VPX bundle."""
    if vpmu_setup._norm_os(overrides.get("os_name")) != "Darwin":
        return _refusal("This patch only applies to the macOS build of VPX.")
    if _vpx_running(overrides):
        return _refusal(
            "Visual Pinball X is running. Quit VPX, then restore.",
            deferred=True,
        )
    app = _resolve_app(overrides)
    library = _library_path(app)
    if library is None or not library.is_file():
        return _refusal("The SDL library was not found in the VPX app bundle.")
    backup = library.parent / BACKUP_NAME
    if not backup.is_file():
        return _refusal("No backup of the stock SDL library was found.")
    try:
        backup_data = backup.read_bytes()
    except OSError as exc:
        return _refusal(f"Could not read the SDL library backup: {exc}")
    state, version = _identify(backup_data)
    if state != "stock_supported":
        return _refusal(
            "The backup is not a recognizable stock SDL library, so it "
            "was not restored."
        )
    try:
        _lib_state, lib_version = _identify(library.read_bytes())
    except OSError:
        lib_version = None
    if lib_version is not None and lib_version != version:
        return _refusal(
            f"The backup is for SDL {version}, but this VPX build uses SDL "
            f"{lib_version}, so it was not restored."
        )
    try:
        _replace_file(library, backup_data)
        installed = library.read_bytes()
    except OSError as exc:
        return _refusal(f"Could not restore the stock SDL library: {exc}")
    if _sha256(installed) != _sha256(backup_data):
        return _refusal("The restored library failed verification.")
    return {
        "success": True,
        "sdl_version": version,
        "library_sha256": _sha256(installed),
        "message": f"Stock SDL {version} library restored.",
    }
