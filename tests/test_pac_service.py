"""Tests for the Pac2VNI Converter service (backend/services/pac_service.py).

Fixtures are real PAC files built with the vendored pac2vni's own test
packer and a DUMMY key (the same throwaway key pac2vni's selftest uses).
No real key appears anywhere in these tests.
"""

import importlib.util
import zipfile
from pathlib import Path

import pytest

from backend.services.pac_service import (
    convert_rows,
    is_valid_key,
    mask_key,
    scan_tables,
)

# pac2vni's built-in selftest dummy key — not a real Pin2DMD key.
DUMMY_KEY_HEX = "00112233445566778899aabbccddeeff"
DUMMY_KEY = bytes.fromhex(DUMMY_KEY_HEX)

FAKE_PAL = bytes([2]) + bytes((i * 7) % 256 for i in range(300))
FAKE_ANIM = b"VPIN" + bytes((i * 13) % 256 for i in range(500))


def _load_pac2vni():
    script = (
        Path(__file__).resolve().parents[1]
        / "backend"
        / "services"
        / "pac"
        / "pac2vni.py"
    )
    spec = importlib.util.spec_from_file_location("pac2vni_vendored", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pac2vni = _load_pac2vni()


def make_pac(path: Path, key: bytes = DUMMY_KEY, version: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pac2vni._make_test_pac(version, key, FAKE_PAL, FAKE_ANIM))
    return path


def rom_dir(tables: Path, table: str, rom: str) -> Path:
    d = tables / table / "pinmame" / "altcolor" / rom
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def tables_dir(tmp_path):
    return tmp_path / "vpinball"


# ── Scan ────────────────────────────────────────────────────────────


def test_scan_finds_loose_pac(tables_dir):
    d = rom_dir(tables_dir, "Table A (Bally 1990)", "roma_10")
    make_pac(d / "roma_10.pac")

    rows = scan_tables(tables_dir)
    assert len(rows) == 1
    row = rows[0]
    assert row["table"] == "Table A (Bally 1990)"
    assert row["rom"] == "roma_10"
    assert row["filename"] == "roma_10.pac"
    assert row["zipped"] is False
    assert row["size"] > 0


def test_scan_skips_converted_folder(tables_dir):
    d = rom_dir(tables_dir, "Table B (Williams 1991)", "romb_20")
    make_pac(d / "romb_20.pac")
    (d / "pin2dmd.vni").write_bytes(b"already converted")

    assert scan_tables(tables_dir) == []


def test_scan_finds_pac_inside_zip(tables_dir):
    d = rom_dir(tables_dir, "Table C (Sega 1992)", "romc_30")
    pac_bytes = pac2vni._make_test_pac(2, DUMMY_KEY, FAKE_PAL, FAKE_ANIM)
    with zipfile.ZipFile(d / "romc pack.zip", "w") as zf:
        zf.writestr("inner/romc_30.pac", pac_bytes)
        zf.writestr("readme.txt", "not a pac")

    rows = scan_tables(tables_dir)
    assert len(rows) == 1
    row = rows[0]
    assert row["zipped"] is True
    assert row["filename"] == "romc_30.pac"
    assert row["member"] == "inner/romc_30.pac"
    assert row["size"] == len(pac_bytes)


def test_scan_ignores_pac_outside_rom_folders(tables_dir):
    table = tables_dir / "Table D (Stern 1993)"
    table.mkdir(parents=True)
    make_pac(table / "stray.pac")
    # Directly in altcolor/ (no ROM subfolder) is not a scan location.
    make_pac(table / "pinmame" / "altcolor" / "stray2.pac")

    assert scan_tables(tables_dir) == []


def test_scan_missing_tables_dir(tables_dir):
    assert scan_tables(tables_dir / "does-not-exist") == []


# ── Convert ─────────────────────────────────────────────────────────


def test_convert_loose_pac(tables_dir):
    d = rom_dir(tables_dir, "Table A (Bally 1990)", "roma_10")
    pac = make_pac(d / "roma_10.pac")
    pac_bytes_before = pac.read_bytes()

    rows = scan_tables(tables_dir)
    results = convert_rows(tables_dir, DUMMY_KEY_HEX, [rows[0]["id"]])

    assert len(results) == 1
    assert results[0]["success"] is True
    assert (d / "pin2dmd.pal").read_bytes() == FAKE_PAL
    assert (d / "pin2dmd.vni").read_bytes() == FAKE_ANIM
    assert results[0]["pal_size"] == len(FAKE_PAL)
    assert results[0]["vni_size"] == len(FAKE_ANIM)
    # Source untouched.
    assert pac.read_bytes() == pac_bytes_before
    # Idempotent: a fresh scan finds nothing left to convert.
    assert scan_tables(tables_dir) == []


def test_convert_zipped_pac(tables_dir):
    d = rom_dir(tables_dir, "Table C (Sega 1992)", "romc_30")
    pac_bytes = pac2vni._make_test_pac(1, DUMMY_KEY, FAKE_PAL, FAKE_ANIM)
    zip_path = d / "romc pack.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("romc_30.pac", pac_bytes)
    zip_bytes_before = zip_path.read_bytes()

    rows = scan_tables(tables_dir)
    results = convert_rows(tables_dir, DUMMY_KEY_HEX, [rows[0]["id"]])

    assert results[0]["success"] is True
    assert (d / "pin2dmd.pal").read_bytes() == FAKE_PAL
    assert (d / "pin2dmd.vni").read_bytes() == FAKE_ANIM
    # Zip untouched and no loose .pac left behind.
    assert zip_path.read_bytes() == zip_bytes_before
    assert not (d / "romc_30.pac").exists()


def test_convert_bad_file_errors_but_batch_continues(tables_dir):
    good = rom_dir(tables_dir, "Good Table (Bally 1990)", "good_10")
    make_pac(good / "good_10.pac")
    bad = rom_dir(tables_dir, "Bad Table (Bally 1990)", "bad_10")
    (bad / "bad_10.pac").write_bytes(b"this is not a pac file at all")

    rows = scan_tables(tables_dir)
    ids = [r["id"] for r in rows]
    results = convert_rows(tables_dir, DUMMY_KEY_HEX, ids)
    by_id = {r["id"]: r for r in results}

    good_row = next(r for r in rows if r["rom"] == "good_10")
    bad_row = next(r for r in rows if r["rom"] == "bad_10")
    assert by_id[good_row["id"]]["success"] is True
    assert by_id[bad_row["id"]]["success"] is False
    assert by_id[bad_row["id"]]["error"]


def test_convert_with_wrong_key_fails_loudly(tables_dir):
    d = rom_dir(tables_dir, "Table A (Bally 1990)", "roma_10")
    make_pac(d / "roma_10.pac")

    rows = scan_tables(tables_dir)
    wrong_key = "ff" * 16
    results = convert_rows(tables_dir, wrong_key, [rows[0]["id"]])

    assert results[0]["success"] is False
    assert results[0]["error"]
    assert not (d / "pin2dmd.vni").exists()
    # The error text must never leak the key that was used.
    assert wrong_key not in results[0]["error"]


def test_convert_requires_valid_key(tables_dir):
    d = rom_dir(tables_dir, "Table A (Bally 1990)", "roma_10")
    make_pac(d / "roma_10.pac")

    rows = scan_tables(tables_dir)
    for bad_key in ("", "xyz", "00" * 8):
        results = convert_rows(tables_dir, bad_key, [rows[0]["id"]])
        assert results[0]["success"] is False
        assert "key" in results[0]["error"].lower()


def test_convert_unknown_id_reports_not_found(tables_dir):
    results = convert_rows(tables_dir, DUMMY_KEY_HEX, ["nope/missing.pac"])
    assert results[0]["success"] is False
    assert "Not found" in results[0]["error"]


# ── Key handling ────────────────────────────────────────────────────


def test_key_validation():
    assert is_valid_key(DUMMY_KEY_HEX)
    assert is_valid_key(DUMMY_KEY_HEX.upper())
    assert is_valid_key(f"  {DUMMY_KEY_HEX}  ")
    assert not is_valid_key("")
    assert not is_valid_key("0011")
    assert not is_valid_key("zz" * 16)
    assert not is_valid_key(DUMMY_KEY_HEX + "00")


def test_mask_key_never_reveals_key():
    masked = mask_key(DUMMY_KEY_HEX)
    assert masked
    assert DUMMY_KEY_HEX not in masked
    assert mask_key("") == ""
