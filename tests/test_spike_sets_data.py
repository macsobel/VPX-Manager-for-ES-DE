"""Tests for the generated Spike set database and its regeneration script.

The generated module (backend/services/spike/sets_data.py) is produced by
backend/services/spike/regen_sets_data.py from VPMU's BSD-3-Clause
``sets_data.cpp``; the expected values below are taken from that public
source file. The parser and license-gate tests use small synthetic
snippets only.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SPIKE_DIR = REPO_ROOT / "backend" / "services" / "spike"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sets_data = _load("spike_sets_data_under_test", SPIKE_DIR / "sets_data.py")
regen = _load("regen_sets_data_under_test", SPIKE_DIR / "regen_sets_data.py")


# ── Generated module ────────────────────────────────────────────────


def test_spike2_sets_nonempty_and_swars_131h():
    assert sets_data.SPIKE2_SETS
    entry = next(s for s in sets_data.SPIKE2_SETS if s["set"] == "swars_131h")
    assert entry["folder"] == "star_wars_le"
    assert entry["title"] == "Star Wars LE 1.31.0"
    assert entry["kernel"] == ("boot/zImage", 0x005C2EA8, 0xEEC4346E)
    assert ("game", 0x006633FC, 0x6A3B24FA) in entry["own"]


def test_spike2_root():
    assert len(sets_data.SPIKE2_ROOT) >= 20
    assert ("root/usr/local/spike/VERSION.txt", 0x0D, 0xF9241EDF) in (
        sets_data.SPIKE2_ROOT
    )
    assert ("root/lib/libc.so.6", 0x0012B650, 0x65B9748B) in (
        sets_data.SPIKE2_ROOT
    )


def test_spike1_sets_gbust_117h():
    entry = next(s for s in sets_data.SPIKE1_SETS if s["set"] == "gbust_117h")
    assert entry["video_key"] is False
    assert entry["files"]


def test_cgc_roms_all_keys_nonempty():
    assert set(sets_data.CGC_ROMS) == {"pf", "cc115", "cc117", "mm", "afm", "mb"}
    for key, files in sets_data.CGC_ROMS.items():
        assert files, key


def test_fh2_roms_nonempty():
    assert sets_data.FH2_ROMS


# ── Parser (synthetic snippet) ──────────────────────────────────────

SNIPPET = r"""
static const KnownFile s2_demo[] = {
   { "game", 0x1000, 0xdeadbeef },
   { "node.hex", 42, 12345 },
};
static const KnownFile kernel_2021 = { "boot/zImage", 0x005c2ea8, 0xeec4346e };
const Spike2Set spike2_sets[] = {
   { "demo_100h", "demo_le", "Demo LE 1.00.0", { "boot/zImage", 0x2000, 0x1234abcd }, s2_demo },
   { "demo_100", "demo_pro", "Demo Pro 1.00.0", kernel_2021, s2_demo },
};
"""


def test_parser_synthetic_snippet():
    parsed = regen.parse_sets_data(SNIPPET)
    assert parsed["arrays"]["s2_demo"] == [
        ("game", 0x1000, 0xDEADBEEF),
        ("node.hex", 42, 12345),
    ]
    assert parsed["singles"]["kernel_2021"] == (
        "boot/zImage", 0x005C2EA8, 0xEEC4346E,
    )
    assert len(parsed["spike2_sets"]) == 2
    inline, named = parsed["spike2_sets"]
    assert inline == {
        "set": "demo_100h",
        "folder": "demo_le",
        "title": "Demo LE 1.00.0",
        "kernel": ("boot/zImage", 0x2000, 0x1234ABCD),
        "own": [("game", 0x1000, 0xDEADBEEF), ("node.hex", 42, 12345)],
    }
    assert named["kernel"] == ("boot/zImage", 0x005C2EA8, 0xEEC4346E)
    assert named["own"] == inline["own"]


# ── License gate ────────────────────────────────────────────────────


def test_verify_license_header_accepts_bsd():
    regen.verify_license_header("// license:BSD-3-Clause\n\n// body\n", "ok.cpp")


def test_verify_license_header_rejects_non_bsd():
    with pytest.raises(regen.LicenseError):
        regen.verify_license_header("// license:GPL-3.0\n", "bad.cpp")
    with pytest.raises(regen.LicenseError):
        regen.verify_license_header("", "empty.cpp")
    with pytest.raises(regen.LicenseError):
        regen.verify_license_header(" // license:BSD-3-Clause\n", "indented.cpp")
