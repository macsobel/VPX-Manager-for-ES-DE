import os
import random
import struct
from pathlib import Path

import pytest

from backend.services.spike import jdiff
from backend.services.spike.manager import (
    SpikePatchManager,
    read_image_assignments,
    sha256_file,
    write_image_assignments,
)

FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF


def make_vpx(path: Path, payload: bytes) -> Path:
    """Write a minimal but genuinely valid OLE compound file (a VPX stand-in)
    with one stream named 'GameData' holding payload (>= 4096 bytes so it
    uses the regular FAT chain)."""
    assert len(payload) >= 4096
    sector_size = 512
    n_stream_sectors = (len(payload) + sector_size - 1) // sector_size
    stream_start = 2
    stream_end = stream_start + n_stream_sectors - 1

    header = bytearray(512)
    header[0:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<H", header, 24, 0x003E)  # minor
    struct.pack_into("<H", header, 26, 0x0003)  # major (v3, 512-byte sectors)
    struct.pack_into("<H", header, 28, 0xFFFE)  # byte order
    struct.pack_into("<H", header, 30, 9)  # sector shift
    struct.pack_into("<H", header, 32, 6)  # mini sector shift
    struct.pack_into("<I", header, 44, 1)  # num FAT sectors
    struct.pack_into("<I", header, 48, 1)  # first directory sector
    struct.pack_into("<I", header, 56, 4096)  # mini stream cutoff
    struct.pack_into("<I", header, 60, ENDOFCHAIN)  # first miniFAT sector
    struct.pack_into("<I", header, 64, 0)  # num miniFAT sectors
    struct.pack_into("<I", header, 68, ENDOFCHAIN)  # first DIFAT sector
    struct.pack_into("<I", header, 72, 0)  # num DIFAT sectors
    struct.pack_into("<I", header, 76, 0)  # DIFAT[0] = FAT sector 0
    for i in range(1, 109):
        struct.pack_into("<I", header, 76 + 4 * i, FREESECT)

    fat = [FREESECT] * 128
    fat[0] = FATSECT
    fat[1] = ENDOFCHAIN
    for s in range(stream_start, stream_end):
        fat[s] = s + 1
    fat[stream_end] = ENDOFCHAIN
    fat_sector = b"".join(struct.pack("<I", e) for e in fat)

    def dir_entry(name, obj_type, child, start, size):
        e = bytearray(128)
        encoded = (name + "\x00").encode("utf-16-le") if name else b""
        e[0 : len(encoded)] = encoded
        struct.pack_into("<H", e, 64, len(encoded))
        e[66] = obj_type
        e[67] = 1
        struct.pack_into("<I", e, 68, NOSTREAM)
        struct.pack_into("<I", e, 72, NOSTREAM)
        struct.pack_into("<I", e, 76, child)
        struct.pack_into("<I", e, 116, start)
        struct.pack_into("<Q", e, 120, size)
        return bytes(e)

    dir_sector = b"".join(
        [
            dir_entry("Root Entry", 5, 1, ENDOFCHAIN, 0),
            dir_entry("GameData", 2, NOSTREAM, stream_start, len(payload)),
            dir_entry("", 0, NOSTREAM, 0, 0),
            dir_entry("", 0, NOSTREAM, 0, 0),
        ]
    )

    padded = payload + b"\x00" * (n_stream_sectors * sector_size - len(payload))
    path.write_bytes(bytes(header) + fat_sector + dir_sector + padded)
    return path


def make_dif(orig: bytes, new: bytes, dif_path: Path) -> Path:
    with open(dif_path, "wb") as f:
        jdiff.generate_patch(orig, new, jdiff.PatchWriter(f))
    return dif_path


@pytest.fixture
def mgr():
    return SpikePatchManager()


@pytest.fixture
def ole_pair(tmp_path):
    """A valid-VPX original/modified pair (same length, in-stream edits)
    and the JojoDiff DIF between them."""
    rng = random.Random(42)
    orig_payload = rng.randbytes(5000)
    new_payload = bytearray(orig_payload)
    new_payload[100:300] = rng.randbytes(200)
    orig_path = make_vpx(tmp_path / "Test Table (Stern 2020).vpx", orig_payload)
    new_path = make_vpx(tmp_path / "expected.vpx", bytes(new_payload))
    dif_path = make_dif(
        orig_path.read_bytes(),
        new_path.read_bytes(),
        tmp_path / "Test Table (Stern 2020).dif",
    )
    return orig_path, new_path, dif_path


def test_round_trip_apply_dif(mgr, tmp_path):
    rng = random.Random(1)
    orig = rng.randbytes(8192)
    new = bytearray(orig)
    new[100:200] = rng.randbytes(100)
    new[1000:1000] = bytes([0xA7, 0xA6, 0x00, 0xFF]) + rng.randbytes(64)
    del new[5000:5100]
    orig_path = tmp_path / "a.bin"
    orig_path.write_bytes(orig)
    dif_path = make_dif(orig, bytes(new), tmp_path / "a.dif")
    out_path = tmp_path / "out.bin"
    before = sha256_file(orig_path)

    mgr.apply_dif(orig_path, dif_path, out_path)

    assert out_path.read_bytes() == bytes(new)
    assert sha256_file(orig_path) == before


def test_patch_table_creates_spike2_copy(mgr, ole_pair):
    orig_path, new_path, dif_path = ole_pair
    before = sha256_file(orig_path)

    res = mgr.patch_table(orig_path, dif_path)

    assert res["success"] is True
    assert res["status"] == "patched"
    patched = Path(res["patched_path"])
    assert patched.name == "Test Table (Stern 2020) [Spike2].vpx"
    assert patched.read_bytes() == new_path.read_bytes()
    assert res["source_sha256"] == before
    assert res["source_size"] == orig_path.stat().st_size
    assert res["patched_sha256"] == sha256_file(patched)
    assert sha256_file(orig_path) == before
    assert res["log"]


def test_patch_table_idempotent(mgr, ole_pair):
    orig_path, _, dif_path = ole_pair
    first = mgr.patch_table(orig_path, dif_path)
    assert first["status"] == "patched"
    mtime = os.path.getmtime(first["patched_path"])

    second = mgr.patch_table(
        orig_path,
        dif_path,
        known_source_sha256=first["source_sha256"],
        known_patched_sha256=first["patched_sha256"],
    )
    assert second["success"] is True
    assert second["status"] == "already_patched"
    assert os.path.getmtime(first["patched_path"]) == mtime


def test_patch_table_conflict_never_overwrites(mgr, ole_pair, tmp_path):
    orig_path, _, dif_path = ole_pair
    stranger = tmp_path / "Test Table (Stern 2020) [Spike2].vpx"
    stranger.write_bytes(b"not ours")

    res = mgr.patch_table(orig_path, dif_path)

    assert res["success"] is False
    assert res["status"] == "conflict"
    assert stranger.read_bytes() == b"not ours"


def test_patch_table_rejects_non_vpx_source(mgr, tmp_path):
    src = tmp_path / "Fake.vpx"
    src.write_bytes(random.Random(3).randbytes(6000))
    dif = make_dif(src.read_bytes(), src.read_bytes(), tmp_path / "Fake.dif")

    res = mgr.patch_table(src, dif)

    assert res["success"] is False
    assert res["status"] == "error"
    assert "not a valid VPX" in res["error"]
    assert not (tmp_path / "Fake [Spike2].vpx").exists()


def test_patch_table_invalid_output_is_removed(mgr, ole_pair, tmp_path):
    orig_path, _, _ = ole_pair
    garbage = random.Random(9).randbytes(len(orig_path.read_bytes()))
    dif = make_dif(orig_path.read_bytes(), garbage, tmp_path / "bad.dif")
    before = sha256_file(orig_path)

    res = mgr.patch_table(orig_path, dif)

    assert res["success"] is False
    assert res["status"] == "error"
    assert "not a valid VPX" in res["error"]
    # Bad output deleted, original untouched
    assert not Path(res["patched_path"]).exists()
    assert sha256_file(orig_path) == before


def test_patch_table_missing_files(mgr, tmp_path):
    res = mgr.patch_table(tmp_path / "nope.vpx", tmp_path / "nope.dif")
    assert res["success"] is False
    assert res["status"] == "error"


def test_match_difs_rom_tokens_and_unmatched(mgr):
    tables = [
        {
            "filename": "Deadpool (Stern 2018) v7.vpx",
            "display_name": "Deadpool (Stern 2018)",
            "rom_name": "dpool_116h",
            "version": "7",
            "author": "JP",
        },
        {
            "filename": "Metallica (Stern 2013).vpx",
            "display_name": "Metallica (Stern 2013)",
            "rom_name": "mtl_170h",
            "version": "",
            "author": "",
        },
    ]
    difs = [
        {"name": "Deadpool_dpool_116h_JP_v7.dif", "path": "/d/dpool.dif"},
        {"name": "Deadpool_dpool_116h_JP_v6.dif", "path": "/d/dpool6.dif"},
        {"name": "ghostbusters.dif", "path": "/d/gb.dif"},
    ]
    matches, unmatched = mgr.match_difs(tables, difs)

    assert matches[0]["name"] == "Deadpool_dpool_116h_JP_v7.dif"
    assert "ROM dpool_116h" in matches[0]["match_reasons"]
    # The v6 DIF is vetoed by the version check; Ghostbusters has no table
    assert {d["name"] for d in unmatched} == {
        "Deadpool_dpool_116h_JP_v6.dif",
        "ghostbusters.dif",
    }
    assert 1 not in matches  # Metallica got nothing


def test_identify_image_game(mgr):
    tables = [
        {
            "filename": "Godzilla (Stern 2021).vpx",
            "display_name": "Godzilla (Stern 2021)",
            "rom_name": "godzilla",
            "version": "",
            "author": "",
        },
        {
            "filename": "Deadpool (Stern 2018).vpx",
            "display_name": "Deadpool (Stern 2018)",
            "rom_name": "dpool_116h",
            "version": "",
            "author": "",
        },
    ]
    hit = mgr.identify_image_game(
        "godzilla_le-1_16_0_spike2.Release.8G.sdcard.raw.zip", tables
    )
    assert hit is not None and hit["rom_name"] == "godzilla"
    hit = mgr.identify_image_game(
        "deadpool_pro-1_16_0.Release.8G.sdcard.raw.zip", tables
    )
    assert hit is not None and hit["rom_name"] == "dpool_116h"
    assert mgr.identify_image_game("unknown_game-1_00_0.sdcard.raw.zip", tables) is None


def test_image_assignments_roundtrip(tmp_path):
    store = tmp_path / "assign.json"
    assert read_image_assignments(store) == {}
    write_image_assignments(store, {"a.zip": {"rom_name": "godzilla"}})
    assert read_image_assignments(store) == {"a.zip": {"rom_name": "godzilla"}}


def test_list_dif_files(mgr, tmp_path):
    (tmp_path / "a.dif").write_bytes(b"x")
    (tmp_path / "b.jdf").write_bytes(b"x")
    (tmp_path / "c.txt").write_bytes(b"x")
    names = [d["name"] for d in mgr.list_dif_files(tmp_path)]
    assert names == ["a.dif", "b.jdf"]
    assert mgr.list_dif_files(tmp_path / "missing") == []
    assert mgr.list_dif_files("") == []
