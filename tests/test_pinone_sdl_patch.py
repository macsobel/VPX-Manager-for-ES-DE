"""Tests for the PinOne Ultra SDL patch tool
(backend/services/pinone_sdl_patch.py).

All fixtures are synthetic: a fake .app bundle holding a fake SDL
library, a registered synthetic patch set (so the real registry's
hashes are never needed to drive the flow), and a fake command
runner standing in for system_profiler and codesign. No real
devices, real VPX installs, or real SDL binaries are used — the
real patch-set data is verified separately against the libraries
it was derived from.
"""

import hashlib
import json
from pathlib import Path

import pytest

from backend.services import pinone_sdl_patch as svc

TEST_VERSION = "9.9.9-test"
TEST_SIZE = 4096
TEST_OFFSETS = (16, 32, 48, 64, 80, 96)


# ── Fixtures / helpers ──────────────────────────────────────────────


def _stock_bytes():
    data = bytearray(TEST_SIZE)
    for offset, stock, _patched in svc._sites(TEST_OFFSETS):
        data[offset : offset + len(stock)] = stock
    return bytes(data)


def _patched_bytes():
    data = bytearray(_stock_bytes())
    for offset, _stock, patched in svc._sites(TEST_OFFSETS):
        data[offset : offset + len(patched)] = patched
    return bytes(data)


@pytest.fixture()
def test_patch_set(monkeypatch):
    """Register a synthetic patch set keyed to the synthetic library."""
    monkeypatch.setitem(
        svc.PATCH_SETS,
        TEST_VERSION,
        {
            "size": TEST_SIZE,
            "stock_sha256": hashlib.sha256(_stock_bytes()).hexdigest(),
            "patched_sha256": hashlib.sha256(_patched_bytes()).hexdigest(),
            "sites": svc._sites(TEST_OFFSETS),
        },
    )


def make_bundle(tmp_path, data):
    """A fake VPinballX .app whose Frameworks hold ``data`` as SDL."""
    app = tmp_path / "VPinballX_BGFX.app"
    frameworks = app / "Contents" / "Frameworks"
    frameworks.mkdir(parents=True)
    library = frameworks / "libSDL3.0.dylib"
    library.write_bytes(data)
    return app, library


def usb_json(devices):
    """system_profiler-shaped JSON with devices nested under a hub."""
    return json.dumps(
        [
            {
                "_dataType": "SPUSBDataType",
                "_items": [
                    {"_name": "USB3.1 Bus", "_items": devices},
                ],
            }
        ]
    )


PINONE = {"_name": "PinOne Ultra", "vendor_id": "0x39f5", "product_id": "0x9208"}
PINONE_XINPUT = {"_name": "PinOne Ultra", "vendor_id": "0x39f5", "product_id": "0x9209"}
PINONE_ORIGINAL = {"_name": "PinOne", "vendor_id": "0x0e8f", "product_id": "0x9207"}
PINONE_ORIGINAL_ALT = {"_name": "PinOne", "vendor_id": "0x0e8f", "product_id": "0x9206"}
DRAGONRISE = {
    "_name": "DragonRise Inc. Generic USB Joystick",
    "vendor_id": "0x0079",
    "product_id": "0x0006",
}
UNRELATED = {"_name": "USB Keyboard", "vendor_id": "0x05ac", "product_id": "0x027e"}


def make_runner(devices=(), codesign_rc=0):
    calls = []

    def runner(argv):
        calls.append(list(argv))
        if argv[0] == "system_profiler":
            return 0, usb_json(list(devices)), ""
        if argv[0] == "ioreg":
            return 0, '<?xml version="1.0"?><plist version="1.0"><array/></plist>', ""
        if argv[0] == "codesign":
            return codesign_rc, "", "codesign failed" if codesign_rc else ""
        raise AssertionError(f"unexpected command: {argv}")

    runner.calls = calls
    return runner


def overrides(app, runner, **extra):
    base = {
        "app": str(app),
        "os_name": "Darwin",
        "runner": runner,
        "vpx_running": False,
    }
    base.update(extra)
    return base


# ── Device detection ────────────────────────────────────────────────


def test_parse_usb_devices_flattens_nested_tree():
    devices = svc.parse_usb_devices(usb_json([PINONE, UNRELATED]))
    assert {(d["vendor_id"], d["product_id"]) for d in devices} == {
        (0x39F5, 0x9208),
        (0x05AC, 0x027E),
    }


def test_parse_usb_devices_bad_json():
    assert svc.parse_usb_devices("not json") == []


def test_detect_pinone_standard_and_xinput_modes():
    for device in (PINONE, PINONE_XINPUT):
        result = svc.detect_devices(runner=make_runner([device]), os_name="Darwin")
        assert result["pinone"] is True
        assert result["dragonrise"] is False
        assert result["found"] == ["PinOne Ultra"]


def test_detect_pinone_pid_outside_reserved_range():
    other = {"_name": "Something", "vendor_id": "0x39f5", "product_id": "0x9300"}
    result = svc.detect_devices(runner=make_runner([other]), os_name="Darwin")
    assert result["pinone"] is False


def test_detect_original_pinone_documented_pids():
    for device in (PINONE_ORIGINAL, PINONE_ORIGINAL_ALT):
        result = svc.detect_devices(runner=make_runner([device]), os_name="Darwin")
        assert result["pinone"] is True
        assert result["dragonrise"] is False
        assert result["found"] == ["PinOne"]


def test_detect_original_pinone_pid_outside_range():
    other = {"_name": "Something", "vendor_id": "0x0e8f", "product_id": "0x9300"}
    result = svc.detect_devices(runner=make_runner([other]), os_name="Darwin")
    assert result["pinone"] is False


def test_detect_original_pinone_range_edges():
    for pid in ("0x9200", "0x92ff"):
        device = {"_name": "PinOne", "vendor_id": "0x0e8f", "product_id": pid}
        result = svc.detect_devices(runner=make_runner([device]), os_name="Darwin")
        assert result["pinone"] is True


def test_detect_pinone_pid_under_wrong_vendor():
    # The 0x92xx PID range alone is not enough: an unrelated vendor's
    # device in that range must not pass the gate.
    other = {"_name": "Something", "vendor_id": "0x1234", "product_id": "0x9207"}
    result = svc.detect_devices(runner=make_runner([other]), os_name="Darwin")
    assert result["pinone"] is False and result["dragonrise"] is False


def test_detect_dragonrise():
    result = svc.detect_devices(runner=make_runner([DRAGONRISE]), os_name="Darwin")
    assert result["dragonrise"] is True
    assert result["pinone"] is False


def test_detect_nothing_plugged_in():
    result = svc.detect_devices(runner=make_runner([UNRELATED]), os_name="Darwin")
    assert result["pinone"] is False and result["dragonrise"] is False
    assert result["found"] == []


def test_detect_skipped_off_mac():
    def exploding_runner(argv):  # pragma: no cover - must not be called
        raise AssertionError("system_profiler must not run off macOS")

    result = svc.detect_devices(runner=exploding_runner, os_name="Linux")
    assert result["pinone"] is False and result["dragonrise"] is False


def test_detect_profiler_failure_is_no_devices():
    result = svc.detect_devices(runner=lambda argv: (1, "", "boom"), os_name="Darwin")
    assert result["pinone"] is False and result["dragonrise"] is False


# ── Status / gating ─────────────────────────────────────────────────


def test_status_ready_when_device_and_stock_library(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    status = svc.patch_status(**overrides(app, make_runner([PINONE])))
    assert status["platform_supported"] is True
    assert status["state"] == "ok"
    assert status["library_state"] == "stock_supported"
    assert status["sdl_version"] == TEST_VERSION
    assert status["device_found"] is True
    assert status["can_apply"] is True


def test_status_ready_with_original_pinone(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    status = svc.patch_status(**overrides(app, make_runner([PINONE_ORIGINAL])))
    assert status["library_state"] == "stock_supported"
    assert status["device_found"] is True
    assert status["can_apply"] is True


def test_status_device_gate_blocks_apply(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    status = svc.patch_status(**overrides(app, make_runner([UNRELATED])))
    assert status["library_state"] == "stock_supported"
    assert status["device_found"] is False
    assert status["can_apply"] is False
    assert "No PinOne Ultra, original PinOne or DragonRise" in status["message"]


def test_status_already_patched(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _patched_bytes())
    status = svc.patch_status(**overrides(app, make_runner([PINONE])))
    assert status["library_state"] == "patched"
    assert status["can_apply"] is False
    assert "already patched" in status["message"]


def test_status_unknown_library(tmp_path):
    app, _library = make_bundle(tmp_path, b"\xde\xad\xbe\xef" * 64)
    status = svc.patch_status(**overrides(app, make_runner([PINONE])))
    assert status["library_state"] == "unknown"
    assert status["can_apply"] is False


def test_status_vpx_running_blocks_apply(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    status = svc.patch_status(
        **overrides(app, make_runner([PINONE]), vpx_running=True)
    )
    assert status["vpx_running"] is True
    assert status["can_apply"] is False


def test_status_non_mac_platform(tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    status = svc.patch_status(
        **overrides(app, make_runner([PINONE]), os_name="Linux")
    )
    assert status["platform_supported"] is False
    assert status["state"] == "not_applicable"
    assert status["can_apply"] is False


def test_apply_refused_off_mac(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    result = svc.apply_patch(
        **overrides(app, make_runner([PINONE]), os_name="Linux")
    )
    assert result["success"] is False
    assert "macOS" in result["error"]


def test_restore_refused_off_mac(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    result = svc.restore_backup(
        **overrides(app, make_runner([PINONE]), os_name="Linux")
    )
    assert result["success"] is False
    assert "macOS" in result["error"]


# ── Apply ───────────────────────────────────────────────────────────


def test_apply_happy_path(test_patch_set, tmp_path):
    app, library = make_bundle(tmp_path, _stock_bytes())
    runner = make_runner([DRAGONRISE])
    result = svc.apply_patch(**overrides(app, runner))
    assert result["success"] is True
    assert result["sdl_version"] == TEST_VERSION
    installed = library.read_bytes()
    assert installed == _patched_bytes()
    assert result["library_sha256"] == hashlib.sha256(installed).hexdigest()
    backup = library.parent / svc.BACKUP_NAME
    assert backup.read_bytes() == _stock_bytes()
    assert any(call[0] == "codesign" for call in runner.calls)


def test_apply_refused_without_device(test_patch_set, tmp_path):
    app, library = make_bundle(tmp_path, _stock_bytes())
    result = svc.apply_patch(**overrides(app, make_runner([])))
    assert result["success"] is False
    assert library.read_bytes() == _stock_bytes()
    assert not (library.parent / svc.BACKUP_NAME).exists()


def test_apply_refused_for_unknown_library(tmp_path):
    app, library = make_bundle(tmp_path, b"\x00" * 128)
    result = svc.apply_patch(**overrides(app, make_runner([PINONE])))
    assert result["success"] is False
    assert "not a known stock build" in result["error"]
    assert library.read_bytes() == b"\x00" * 128


def test_apply_refused_when_already_patched(test_patch_set, tmp_path):
    app, library = make_bundle(tmp_path, _patched_bytes())
    result = svc.apply_patch(**overrides(app, make_runner([PINONE])))
    assert result["success"] is False
    assert result.get("already_patched") is True
    assert library.read_bytes() == _patched_bytes()


def test_apply_deferred_while_vpx_running(test_patch_set, tmp_path):
    app, library = make_bundle(tmp_path, _stock_bytes())
    result = svc.apply_patch(
        **overrides(app, make_runner([PINONE]), vpx_running=True)
    )
    assert result["success"] is False
    assert result.get("deferred") is True
    assert library.read_bytes() == _stock_bytes()


def test_apply_codesign_failure_restores_stock(test_patch_set, tmp_path):
    app, library = make_bundle(tmp_path, _stock_bytes())
    runner = make_runner([PINONE], codesign_rc=1)
    result = svc.apply_patch(**overrides(app, runner))
    assert result["success"] is False
    assert "stock library" in result["error"]
    assert library.read_bytes() == _stock_bytes()


# ── Restore ─────────────────────────────────────────────────────────


def test_restore_round_trip(test_patch_set, tmp_path):
    app, library = make_bundle(tmp_path, _stock_bytes())
    runner = make_runner([PINONE])
    assert svc.apply_patch(**overrides(app, runner))["success"] is True
    result = svc.restore_backup(**overrides(app, runner))
    assert result["success"] is True
    assert library.read_bytes() == _stock_bytes()
    status = svc.patch_status(**overrides(app, runner))
    assert status["library_state"] == "stock_supported"
    assert status["backup_available"] is True


def test_restore_without_backup(test_patch_set, tmp_path):
    app, _library = make_bundle(tmp_path, _stock_bytes())
    result = svc.restore_backup(**overrides(app, make_runner([PINONE])))
    assert result["success"] is False
    assert "No backup" in result["error"]


def test_restore_deferred_while_vpx_running(test_patch_set, tmp_path):
    app, library = make_bundle(tmp_path, _stock_bytes())
    runner = make_runner([PINONE])
    assert svc.apply_patch(**overrides(app, runner))["success"] is True
    result = svc.restore_backup(
        **overrides(app, runner, vpx_running=True)
    )
    assert result["success"] is False
    assert result.get("deferred") is True
    assert library.read_bytes() == _patched_bytes()


# ── The real patch-set data ─────────────────────────────────────────


def test_real_patch_sets_are_internally_consistent():
    assert set(svc.PATCH_SETS) == {"3.4.22", "3.4.20"}
    for patch_set in svc.PATCH_SETS.values():
        assert len(patch_set["stock_sha256"]) == 64
        assert len(patch_set["sites"]) == 6
        # Applying the sites to a stock-site buffer changes exactly
        # 15 bytes, all inside the sites (the documented patch).
        data = bytearray(patch_set["size"])
        for offset, stock, _p in patch_set["sites"]:
            data[offset : offset + len(stock)] = stock
        before = bytes(data)
        for offset, _s, patched in patch_set["sites"]:
            data[offset : offset + len(patched)] = patched
        diffs = sum(1 for a, b in zip(before, bytes(data)) if a != b)
        assert diffs == 15


def test_real_patch_set_sizes():
    assert svc.PATCH_SETS["3.4.22"]["size"] == 2871984
    assert svc.PATCH_SETS["3.4.20"]["size"] == 2838544
    assert (
        svc.PATCH_SETS["3.4.22"]["patched_sha256"]
        == "0f7713eb0bbba42fbaaea0b467f8aa839a32ffdb18c42739287dae9676d6761e"
    )
    assert len(svc.PATCH_SETS["3.4.22"]["unsigned_stock_sha256"]) == 64
    assert len(svc.PATCH_SETS["3.4.22"]["unsigned_patched_sha256"]) == 64


# ── Signature-independent Mach-O matching & VPX update refresh ───────


def _make_macho_lib(sites, patched=False, sig_bytes=b"SIG-RC1-" * 4):
    """Build a minimal valid 64-bit Mach-O with LC_CODE_SIGNATURE at tail."""
    import struct

    code_size = 256
    header_size = 32
    lc_size = 16
    dataoff = code_size
    buf = bytearray(code_size + len(sig_bytes))
    # Mach-O 64-bit header: magic, cputype, cpusubtype, filetype, ncmds=1, sizeofcmds=16
    struct.pack_into("<IIIIIIII", buf, 0, 0xFEEDFACF, 0x0100000C, 0, 6, 1, lc_size, 0, 0)
    # LC_CODE_SIGNATURE (0x1d), cmdsize=16, dataoff, datasize
    struct.pack_into("<IIII", buf, header_size, 0x1D, lc_size, dataoff, len(sig_bytes))
    for offset, stock, pat in sites:
        buf[offset : offset + len(stock)] = pat if patched else stock
    buf[dataoff:] = sig_bytes
    return bytes(buf)


def test_resigned_macho_stock_library_recognized_and_patched(monkeypatch, tmp_path):
    sites = svc._sites((64, 80, 96, 112, 128, 144))
    rc1 = _make_macho_lib(sites, patched=False, sig_bytes=b"RC1-SIGN" * 4)
    rc1_patched = _make_macho_lib(sites, patched=True, sig_bytes=b"RC1-SIGN" * 4)
    rc4 = _make_macho_lib(sites, patched=False, sig_bytes=b"RC4-NEW!" * 4)

    unsigned_stock = svc._sha256(svc._macho_unsigned_payload(rc1))
    unsigned_patched = svc._sha256(svc._macho_unsigned_payload(rc1_patched))

    monkeypatch.setattr(
        svc,
        "PATCH_SETS",
        {
            "3.4.22": {
                "size": len(rc1),
                "stock_sha256": svc._sha256(rc1),
                "patched_sha256": svc._sha256(rc1_patched),
                "unsigned_stock_sha256": unsigned_stock,
                "unsigned_patched_sha256": unsigned_patched,
                "sites": sites,
            }
        },
    )

    # RC4 has a different whole-file SHA-256 due to a fresh code signature,
    # but identical unsigned Mach-O payload: must be recognized and patchable.
    assert svc._sha256(rc4) != svc._sha256(rc1)
    app, library = make_bundle(tmp_path, rc4)
    runner = make_runner([PINONE])

    status = svc.patch_status(**overrides(app, runner))
    assert status["library_state"] == "stock_supported"
    assert status["sdl_version"] == "3.4.22"
    assert status["can_apply"] is True

    res = svc.apply_patch(**overrides(app, runner))
    assert res["success"] is True, res
    assert svc.patch_status(**overrides(app, runner))["library_state"] == "patched"

    # Simulate installing a newer VPX build (RC5) over the patched bundle:
    # status must immediately flip back to stock_supported and re-apply
    # must refresh the backup to RC5's stock signature.
    rc5 = _make_macho_lib(sites, patched=False, sig_bytes=b"RC5-NEWS" * 4)
    library.write_bytes(rc5)
    status2 = svc.patch_status(**overrides(app, runner))
    assert status2["library_state"] == "stock_supported"
    assert status2["can_apply"] is True

    res2 = svc.apply_patch(**overrides(app, runner))
    assert res2["success"] is True, res2
    assert (library.parent / svc.BACKUP_NAME).read_bytes() == rc5

    # Changing even one byte in the unsigned code area must be rejected.
    tampered = bytearray(rc5)
    tampered[200] ^= 0xFF
    library.write_bytes(bytes(tampered))
    assert svc.patch_status(**overrides(app, runner))["library_state"] == "unknown"


def test_tools_js_refreshes_pinone_after_vpx_updates():
    from pathlib import Path

    tools_js = (
        Path(__file__).resolve().parents[1] / "frontend" / "pages" / "tools.js"
    ).read_text(encoding="utf-8")
    assert "fetch('/api/tools/pinone-sdl/status', { cache: 'no-store' })" in tools_js
    # All four VPX Standalone mutation paths (drop, update, rollback, remove)
    # refresh PinOne SDL status right after loadVpxStandaloneStatus().
    assert tools_js.count("this.loadVpxStandaloneStatus();\n                this.loadPinoneSdlStatus();") >= 2
    assert tools_js.count("this.loadPinoneSdlStatus();") >= 6


def test_detect_devices_falls_back_to_spusbhostdatatype_on_macos26():
    """On macOS 26/27 (Tahoe+), SPUSBDataType returns empty; SPUSBHostDataType
    must be queried next and find both PinOne Ultra and DragonRise."""
    calls = []

    def runner(argv):
        calls.append(argv)
        if argv == ["system_profiler", "SPUSBDataType", "-json"]:
            return 0, json.dumps({"SPUSBDataType": []}), ""
        if argv == ["system_profiler", "SPUSBHostDataType", "-json"]:
            return (
                0,
                json.dumps(
                    {
                        "SPUSBHostDataType": [
                            {
                                "_name": "USB Bus",
                                "_items": [
                                    {
                                        "_name": "PinOne Ultra",
                                        "USBDeviceVendorID": "0x39f5",
                                        "USBDeviceProductID": "0x9208",
                                    },
                                    {
                                        "_name": "Generic USB Joystick",
                                        "vendor_id": "0x0079",
                                        "product_id": "0x0006",
                                    },
                                ],
                            }
                        ]
                    }
                ),
                "",
            )
        return 1, "", "unexpected"

    result = svc.detect_devices(runner=runner, os_name="Darwin")
    assert result["pinone"] is True
    assert result["dragonrise"] is True
    assert "PinOne Ultra" in result["found"]
    assert "Generic USB Joystick" in result["found"]
    assert calls == [
        ["system_profiler", "SPUSBDataType", "-json"],
        ["system_profiler", "SPUSBHostDataType", "-json"],
    ]


def test_detect_devices_falls_back_to_ioreg_plist():
    """When both system_profiler data types return empty, ioreg XML plist is used."""
    import plistlib

    plist_xml = plistlib.dumps(
        [
            {
                "USB Product Name": "PinOne Ultra",
                "idVendor": 0x39F5,
                "idProduct": 0x9208,
            },
            {
                "IORegistryEntryName": "DragonRise Inc. Generic USB Joystick",
                "idVendor": 0x0079,
                "idProduct": 0x0006,
            },
        ]
    ).decode("utf-8")

    def runner(argv):
        if argv[0] == "system_profiler":
            return 0, "{}", ""
        if argv == ["ioreg", "-r", "-c", "IOUSBHostDevice", "-a"]:
            return 0, plist_xml, ""
        return 1, "", "unexpected"

    result = svc.detect_devices(runner=runner, os_name="Darwin")
    assert result["pinone"] is True
    assert result["dragonrise"] is True
    assert result["found"] == ["PinOne Ultra", "DragonRise Inc. Generic USB Joystick"]


