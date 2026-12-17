"""Tests for the Spike 1 set builder paths (SD-card images).

Synthetic fixtures only: tiny ext2 filesystems assembled with the
Spike 2 suite's writer, a fake Spike 1 database injected via ``db=``,
plus hand-rolled images for the two diskimg paths the Spike 2
fixtures never exercised — an MBR extended-partition (EBR) chain and
a sparse file reaching the triple-indirect block range.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

from test_spike_set_builder import BLOCK, SECTOR, Ext2Writer, build_fat16  # noqa: E402

from backend.services.spike import diskimg, set_builder  # noqa: E402


def _crc(data):
    return zlib.crc32(data) & 0xFFFFFFFF


# ── Canonical Spike 1 fixture ───────────────────────────────────────

FOLDER = "testgame_le"
GAME_BYTES = b"fake spike1 game binary\n" * 40
IMAGE_BYTES = b"SPIKE1IMAGE" * 300
SONG_BYTES = b"song-data" * 25
CLIP_BYTES = b"video-clip" * 30

# The set's files: top-level files plus clip.bin, which lives under
# video/ on the card and flattens to its bare name in the set.
SET_FILES = {
    "game": GAME_BYTES,
    "image.bin": IMAGE_BYTES,
    "song.bin": SONG_BYTES,
    "clip.bin": CLIP_BYTES,
}


def _fake_db():
    return SimpleNamespace(
        SPIKE2_ROOT=[],
        SPIKE2_SETS=[],
        SPIKE1_SETS=[{
            "set": "tgame_100h",
            "folder": FOLDER,
            "title": "Test Game LE 1.00.0",
            "video_key": False,
            "files": [(name, len(data), _crc(data))
                      for name, data in SET_FILES.items()],
        }],
    )


def _assemble(tmp_path, partitions, name="card.raw"):
    """An MBR image from [(type, bytes)] partitions at 64-sector gaps."""
    parts = []
    start = 64
    for ptype, data in partitions:
        parts.append((ptype, start, data))
        start += len(data) // SECTOR + 64
    total = max(s + len(d) // SECTOR for _t, s, d in parts)
    img = bytearray(total * SECTOR)
    for i, (ptype, start, data) in enumerate(parts):
        img[start * SECTOR:start * SECTOR + len(data)] = data
        entry = struct.pack("<B3sB3sII", 0, b"\x00\x02\x00", ptype,
                            b"\x00\x02\x00", start, len(data) // SECTOR)
        img[446 + i * 16:446 + (i + 1) * 16] = entry
    img[510:512] = b"\x55\xaa"
    path = Path(tmp_path) / name
    path.write_bytes(bytes(img))
    return path


def _spike1_fs(*, conagent=False):
    fs = Ext2Writer(extents=True)
    fs.add_file(f"/{FOLDER}/game", GAME_BYTES)
    fs.add_file(f"/{FOLDER}/image.bin", IMAGE_BYTES)
    fs.add_file(f"/{FOLDER}/song.bin", SONG_BYTES)
    fs.add_file(f"/{FOLDER}/video/clip.bin", CLIP_BYTES)
    fs.add_file(f"/{FOLDER}/assets/ignored.bin", b"not part of the set")
    if conagent:
        fs.add_file(f"/{FOLDER}/conagent", b"conagent-bytes" * 10)
    # A decoy folder that is no known game must not disturb anything.
    fs.add_file("/other/game", b"decoy")
    fs.add_file("/other/image.bin", b"decoy")
    return fs.render()


# ── Dispatch + build ────────────────────────────────────────────────


def test_spike1_image_identifies_and_builds(tmp_path):
    path = _assemble(tmp_path, [(0x83, _spike1_fs())])
    db = _fake_db()
    info = set_builder.identify_source(path, db=db)
    assert info["system"] == "spike1"
    assert info["source"] == "image"
    assert info["matched_set"] == "tgame_100h"

    out_dir = tmp_path / "out"
    result = set_builder.build_set(path, out_dir, db=db)
    assert result["success"], result
    assert result["system"] == "spike1"
    with zipfile.ZipFile(out_dir / "tgame_100h.zip") as zf:
        # Flat: video/ flattened, assets/ excluded, decoy excluded.
        assert sorted(zf.namelist()) == sorted(SET_FILES)
        for info in zf.infolist():
            assert info.extra == b""
            assert info.compress_type == zipfile.ZIP_STORED


def test_conagent_and_kernel_dispatch_to_spike2(tmp_path):
    # The same folder WITH conagent, plus a FAT kernel partition, is
    # structurally Spike 2 — dispatch never consults the database.
    fat = build_fat16(b"fake zImage kernel for tests\n" * 40)
    path = _assemble(tmp_path, [(0x06, fat), (0x83, _spike1_fs(conagent=True))])
    info = set_builder.identify_source(path, db=_fake_db())
    assert info["system"] == "spike2"


def test_spike1_crc_mismatch_reports_corruption(tmp_path):
    fs = Ext2Writer(extents=True)
    flipped = bytearray(IMAGE_BYTES)
    flipped[0] ^= 0xFF
    fs.add_file(f"/{FOLDER}/game", GAME_BYTES)
    fs.add_file(f"/{FOLDER}/image.bin", bytes(flipped))
    fs.add_file(f"/{FOLDER}/song.bin", SONG_BYTES)
    fs.add_file(f"/{FOLDER}/video/clip.bin", CLIP_BYTES)
    path = _assemble(tmp_path, [(0x83, fs.render())])
    # image.bin's CRC is never an identification input (it differs
    # per card), so corrupt a file whose CRC does identify: song.bin.
    fs2 = Ext2Writer(extents=True)
    bad_song = bytearray(SONG_BYTES)
    bad_song[0] ^= 0xFF
    fs2.add_file(f"/{FOLDER}/game", GAME_BYTES)
    fs2.add_file(f"/{FOLDER}/image.bin", IMAGE_BYTES)
    fs2.add_file(f"/{FOLDER}/song.bin", bytes(bad_song))
    fs2.add_file(f"/{FOLDER}/video/clip.bin", CLIP_BYTES)
    path = _assemble(tmp_path, [(0x83, fs2.render())], name="card2.raw")
    result = set_builder.build_set(path, tmp_path / "out", db=_fake_db())
    assert not result["success"]
    assert "CRC/size mismatch for song.bin" in result["error"]
    assert "uncleanly unmounted" in result["error"]


# ── ELG sets (games inside the root filesystem) ─────────────────────

ELG_FOLDER = "tf-elg"
ELG_FILES = {
    "gamer": b"elg program" * 30,
    "data.bin": b"elg data" * 40,
    "theme.bin": b"elg theme" * 20,
}


def _elg_db():
    return SimpleNamespace(
        SPIKE2_ROOT=[],
        SPIKE2_SETS=[],
        SPIKE1_SETS=[{
            "set": "tfcp_100",
            "folder": ELG_FOLDER,
            "title": "TF ELG 1.00.0",
            "video_key": False,
            "files": [(name, len(data), _crc(data))
                      for name, data in ELG_FILES.items()],
        }],
    )


def test_elg_set_builds_from_root_filesystem(tmp_path):
    fs = Ext2Writer(extents=False)
    fs.add_file("/lib/libc.so.6", b"lib")
    fs.add_file("/etc/spike.conf", b"cfg")
    fs.add_file(f"/usr/local/games/{ELG_FOLDER}/gamer", ELG_FILES["gamer"])
    fs.add_file(f"/usr/local/games/{ELG_FOLDER}/data.bin",
                ELG_FILES["data.bin"])
    # sounds/ flattens like video/ does on a card.
    fs.add_file(f"/usr/local/games/{ELG_FOLDER}/sounds/theme.bin",
                ELG_FILES["theme.bin"])
    path = _assemble(tmp_path, [(0x83, fs.render())])
    db = _elg_db()
    info = set_builder.identify_source(path, db=db)
    assert info["system"] == "spike1"
    assert info["matched_set"] == "tfcp_100"
    result = set_builder.build_set(path, tmp_path / "out", db=db)
    assert result["success"], result
    with zipfile.ZipFile(tmp_path / "out" / "tfcp_100.zip") as zf:
        assert sorted(zf.namelist()) == sorted(ELG_FILES)


# ── EBR chain ───────────────────────────────────────────────────────


def _assemble_ebr_image(tmp_path, logical2_fs):
    primary = Ext2Writer(extents=True)
    primary.add_file("/lib/placeholder", b"x")
    primary_bytes = primary.render()
    logical1 = Ext2Writer(extents=True)
    logical1.add_file("/readme.txt", b"hi")
    l1_bytes = logical1.render()

    def entry(ptype, start, count):
        return struct.pack("<B3sB3sII", 0, b"\x00\x02\x00", ptype,
                           b"\x00\x02\x00", start, count)

    img = bytearray(2700 * SECTOR)
    img[446:462] = entry(0x83, 64, len(primary_bytes) // SECTOR)
    img[462:478] = entry(0x05, 1024, 2700 - 1024)  # extended partition
    img[510:512] = b"\x55\xaa"
    img[64 * SECTOR:64 * SECTOR + len(primary_bytes)] = primary_bytes
    # EBR 1 at 1024: logical 1 right after a gap; next EBR at +1024
    # (relative to the extended partition's start).
    ebr1 = 1024 * SECTOR
    img[ebr1 + 446:ebr1 + 462] = entry(0x83, 64, len(l1_bytes) // SECTOR)
    img[ebr1 + 462:ebr1 + 478] = entry(0x05, 1024, 2700 - 2048)
    img[ebr1 + 510:ebr1 + 512] = b"\x55\xaa"
    img[(1024 + 64) * SECTOR:(1024 + 64) * SECTOR + len(l1_bytes)] = l1_bytes
    # EBR 2 at 2048: logical 2; no next EBR.
    ebr2 = 2048 * SECTOR
    img[ebr2 + 446:ebr2 + 462] = entry(0x83, 64, len(logical2_fs) // SECTOR)
    img[ebr2 + 510:ebr2 + 512] = b"\x55\xaa"
    img[(2048 + 64) * SECTOR:(2048 + 64) * SECTOR + len(logical2_fs)] = \
        logical2_fs
    path = Path(tmp_path) / "ebr.raw"
    path.write_bytes(bytes(img))
    return path


def test_ebr_chain_partitions_and_build(tmp_path):
    path = _assemble_ebr_image(tmp_path, _spike1_fs())
    with diskimg.open_image(path) as image:
        parts = diskimg.partitions(image)
    starts = [(p.start_sector, p.logical) for p in parts]
    assert starts == [(64, False), (1088, True), (2112, True)]
    # The Spike 1 game lives in the SECOND logical partition; only a
    # correct EBR chain walk ever reaches it.
    result = set_builder.build_set(path, tmp_path / "out", db=_fake_db())
    assert result["success"], result
    assert result["set"] == "tgame_100h"


# ── Triple-indirect blocks (sparse file) ────────────────────────────

TRIPLE_FIRST = 12 + 256 + 256 * 256  # first triple-indirect logical block


def _triple_image(tmp_path):
    img = bytearray(256 * BLOCK)
    sb = bytearray(BLOCK)
    struct.pack_into("<I", sb, 0, 64)        # inodes_count
    struct.pack_into("<I", sb, 4, 256)       # blocks_count
    struct.pack_into("<I", sb, 20, 1)        # first_data_block
    struct.pack_into("<I", sb, 24, 0)        # log_block_size (1 KiB)
    struct.pack_into("<I", sb, 32, 8192)     # blocks/group
    struct.pack_into("<I", sb, 40, 64)       # inodes/group
    struct.pack_into("<H", sb, 56, 0xEF53)   # magic
    struct.pack_into("<I", sb, 76, 1)        # rev_level
    struct.pack_into("<I", sb, 84, 11)       # first_ino
    struct.pack_into("<H", sb, 88, 128)      # inode_size
    struct.pack_into("<I", sb, 96, 0x02)     # incompat: filetype only
    struct.pack_into("<H", sb, 254, 32)      # desc_size
    img[BLOCK:2 * BLOCK] = sb
    struct.pack_into("<III", img, 2 * BLOCK, 3, 4, 5)  # group desc

    head = b"HEAD-DATA " * 8
    tail1 = b"TAIL-ONE " * 8
    tail2 = b"TAIL-TWO " * 8
    # Data blocks: 20 = head, 24/25 = the two triple-range blocks.
    # Pointer blocks: 21 = triple, 22 = double level, 23 = single level.
    img[20 * BLOCK:20 * BLOCK + len(head)] = head
    img[24 * BLOCK:24 * BLOCK + len(tail1)] = tail1
    img[25 * BLOCK:25 * BLOCK + len(tail2)] = tail2
    struct.pack_into("<I", img, 21 * BLOCK, 22)
    struct.pack_into("<I", img, 22 * BLOCK, 23)
    struct.pack_into("<II", img, 23 * BLOCK, 24, 25)

    dirb = bytearray(BLOCK)

    def dent(off, ino, rec_len, name, ftype):
        raw = name.encode()
        struct.pack_into("<IHBB", dirb, off, ino, rec_len, len(raw), ftype)
        dirb[off + 8:off + 8 + len(raw)] = raw

    dent(0, 2, 12, ".", 2)
    dent(12, 2, 12, "..", 2)
    dent(24, 11, BLOCK - 24, "big.bin", 1)
    img[26 * BLOCK:27 * BLOCK] = dirb

    def inode(ino, mode, size, blocks15, links=1):
        raw = bytearray(128)
        struct.pack_into("<H", raw, 0, mode)
        struct.pack_into("<I", raw, 4, size)
        struct.pack_into("<H", raw, 26, links)
        for i, b in enumerate(blocks15):
            struct.pack_into("<I", raw, 40 + i * 4, b)
        off = 5 * BLOCK + (ino - 1) * 128
        img[off:off + 128] = raw

    inode(2, 0o40755, BLOCK, [26] + [0] * 14, links=2)
    size = (TRIPLE_FIRST + 2) * BLOCK
    inode(11, 0o100644, size, [20] + [0] * 13 + [21])
    path = Path(tmp_path) / "triple.raw"
    path.write_bytes(bytes(img))
    return path, head, tail1, tail2


def test_triple_indirect_sparse_file_reads(tmp_path):
    path, head, tail1, tail2 = _triple_image(tmp_path)
    with diskimg.open_image(path) as image:
        part = diskimg.Partition(0, 512, 0x83)
        vol = diskimg.ExtVolume(image, part)
        found = vol.resolve("/big.bin")
        assert found is not None and found.kind == "file"
        data = b"".join(found.chunks())
    assert len(data) == (TRIPLE_FIRST + 2) * BLOCK
    assert data[:len(head)] == head
    # A hole in the double-indirect range reads back as zeros.
    hole = data[1000 * BLOCK:1001 * BLOCK]
    assert hole == b"\x00" * BLOCK
    # The two blocks past the triple-indirect boundary.
    assert data[TRIPLE_FIRST * BLOCK:
                TRIPLE_FIRST * BLOCK + len(tail1)] == tail1
    assert data[(TRIPLE_FIRST + 1) * BLOCK:
                (TRIPLE_FIRST + 1) * BLOCK + len(tail2)] == tail2


# ── Refusals and PinMAME-only sets (real database) ──────────────────


def test_spike3_build_refused_by_name(tmp_path):
    path = tmp_path / "pokemon_le-0_87_0_spike3.Release.sdcard.raw.zip"
    path.write_bytes(b"not even an image")
    result = set_builder.build_set(path, tmp_path / "out")
    assert not result["success"]
    assert result["system"] == "spike3"
    assert "Spike 3 isn't supported" in result["error"]


def test_pinmame_only_set_recognized_but_not_buildable(tmp_path):
    # Ghostbusters 1.12 exists in PinMAME (a clone of the 1.17 parent)
    # but the builder database carries no file list for it.
    info = set_builder.expected_image("gbust_112h")
    assert info is not None
    assert info["system"] == "spike1"
    assert info["folder"] == "ghostbusters_le"
    rows = {r["set"]: r for r in set_builder.sets_index()}
    assert rows["gbust_112h"]["buildable"] is False
    assert rows["gbust_117h"]["buildable"] is True

    fs = Ext2Writer(extents=True)
    fs.add_file("/ghostbusters_le/game", b"x" * 100)
    fs.add_file("/ghostbusters_le/image.bin", b"y" * 100)
    path = _assemble(tmp_path, [(0x83, fs.render())])
    result = set_builder.build_set(
        path, tmp_path / "out", expected_set="gbust_112h")
    assert not result["success"]
    assert "PinMAME supports gbust_112h" in result["error"]
    assert "database doesn't carry" in result["error"]
