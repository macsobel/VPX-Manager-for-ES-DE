"""Tests for the Spike 2 set builder (backend/services/spike/).

All fixtures are SYNTHETIC: a tiny disk image (MBR + FAT16 boot
partition + two ext2 filesystems) is assembled byte-by-byte in a temp
dir at test time, and a fake CRC database is injected via ``db=``.
No real ROMs, SD-card images or table files are used anywhere.

Fixture layout (1 KiB ext blocks, 512-byte sectors):

- partition 1: FAT16, root dir holds ``ZIMAGE`` (the kernel);
- partition 2: ext2 (classic indirect blocks) root filesystem with
  /lib, /etc, /usr and the files the fake db lists under ``root/`` —
  ``libc.so.6`` is deliberately >12 blocks so single-indirect block
  mapping is exercised;
- partition 3: ext2 with the extents flag set; the game folder
  ``test_game_le`` holds ``game`` (a depth-0 extent inode),
  ``image.bin``, two more top-level files, a symlink (skipped) and an
  ``assets/`` subfolder.
"""

import struct
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.spike.set_builder import (
    build_set,
    expected_image,
    identify_image,
    sets_index,
)
from backend.services.spike_service import _set_zip_info

BLOCK = 1024
SECTOR = 512

# ── Canonical fixture contents ──────────────────────────────────────

KERNEL_BYTES = b"fake zImage kernel for tests\n" * 40
VERSION_BYTES = b"1.00.0\n"

ROOT_CONTENTS = {
    "root/lib/libc.so.6": bytes(((i * 31) + 7) % 256
                                 for i in range(14 * BLOCK + 37)),
    "root/usr/local/spike/VERSION.txt": VERSION_BYTES,
    "root/etc/spike.conf": b"# spike test config\nkey=value\n",
}

GAME_CONTENTS = {
    "game": b"fake game binary\n" * 30,
    "image.bin": b"IMAGEBIN" * 100,
    "conagent": b"conagent-bytes" * 10,
    "update.hex": b":10000000FF\n" * 20,
}
ASSET_CONTENTS = {"assets/logo.raw": b"LOGO" * 50}

FOLDER = "test_game_le"
SET_NAME = "test_100h"


def _crc(data):
    return zlib.crc32(data) & 0xFFFFFFFF


def _fake_db():
    return SimpleNamespace(
        SPIKE2_ROOT=[(name, len(data), _crc(data))
                     for name, data in ROOT_CONTENTS.items()],
        SPIKE2_SETS=[{
            "set": SET_NAME,
            "folder": FOLDER,
            "title": "Test Game LE 1.00.0",
            "kernel": ("boot/zImage", len(KERNEL_BYTES), _crc(KERNEL_BYTES)),
            "own": [(name, len(data), _crc(data))
                    for name, data in GAME_CONTENTS.items()],
        }],
    )


# ── Minimal ext2 writer ─────────────────────────────────────────────


class _Node:
    def __init__(self, kind, data=b"", target=""):
        self.kind = kind            # "dir" | "file" | "symlink"
        self.data = data
        self.target = target
        self.children = []          # child names, insertion order
        self.ino = 0
        self.blocks = []            # data block numbers
        self.indirect = 0
        self.dir_bytes = b""


class Ext2Writer:
    """A compact ext2 image writer: one block group, direct blocks
    (plus a single-indirect block when a file needs it), linear
    directories; optionally extents inodes instead of classic ones."""

    TOTAL_BLOCKS = 256
    INODES = 64
    INODE_TABLE_BLOCK = 5
    FIRST_DATA_BLOCK = 13

    def __init__(self, extents=False):
        self.extents = extents
        self.nodes = {"/": _Node("dir")}
        self._next_ino = 11
        self.nodes["/"].ino = 2

    # tree building ---------------------------------------------------

    def _parent(self, path):
        parent = path.rsplit("/", 1)[0] or "/"
        return self.nodes[parent]

    def add_dir(self, path):
        if path in self.nodes:
            return
        parent_path = path.rsplit("/", 1)[0] or "/"
        if parent_path not in self.nodes:
            self.add_dir(parent_path)
        node = _Node("dir")
        node.ino = self._next_ino
        self._next_ino += 1
        self.nodes[path] = node
        self._parent(path).children.append(path.rsplit("/", 1)[1])

    def add_file(self, path, data):
        self.add_dir(path.rsplit("/", 1)[0] or "/")
        node = _Node("file", data=data)
        node.ino = self._next_ino
        self._next_ino += 1
        self.nodes[path] = node
        self._parent(path).children.append(path.rsplit("/", 1)[1])

    def add_symlink(self, path, target):
        self.add_dir(path.rsplit("/", 1)[0] or "/")
        node = _Node("symlink", target=target)
        node.ino = self._next_ino
        self._next_ino += 1
        self.nodes[path] = node
        self._parent(path).children.append(path.rsplit("/", 1)[1])

    # rendering ---------------------------------------------------------

    def _dir_bytes(self, path, node):
        parent_path = path.rsplit("/", 1)[0] or "/"
        parent_ino = self.nodes[parent_path].ino if path != "/" else 2
        entries = [(".", node.ino, 2), ("..", parent_ino, 2)]
        for child in node.children:
            child_node = self.nodes[path.rstrip("/") + "/" + child] \
                if path != "/" else self.nodes["/" + child]
            ftype = {"dir": 2, "file": 1, "symlink": 7}[child_node.kind]
            entries.append((child, child_node.ino, ftype))
        out = bytearray()
        for i, (name, ino, ftype) in enumerate(entries):
            raw = name.encode()
            if i == len(entries) - 1:
                rec_len = BLOCK - len(out)
            else:
                rec_len = (8 + len(raw) + 3) & ~3
            entry = struct.pack("<IHBB", ino, rec_len, len(raw), ftype)
            out += entry + raw
            out += b"\x00" * (rec_len - 8 - len(raw))
        return bytes(out)

    def render(self):
        # Assign data blocks.
        next_block = self.FIRST_DATA_BLOCK
        for path, node in self.nodes.items():
            if node.kind == "dir":
                node.dir_bytes = self._dir_bytes(path, node)
                node.blocks = [next_block]
                next_block += 1
            elif node.kind == "file":
                nblocks = (len(node.data) + BLOCK - 1) // BLOCK
                node.blocks = list(range(next_block, next_block + nblocks))
                next_block += nblocks
                if not self.extents and nblocks > 12:
                    node.indirect = next_block
                    next_block += 1
            elif node.kind == "symlink" and len(node.target) >= 60:
                node.blocks = [next_block]
                next_block += 1
        assert next_block <= self.TOTAL_BLOCKS

        img = bytearray(self.TOTAL_BLOCKS * BLOCK)
        # Superblock (at byte 1024).
        sb = bytearray(BLOCK)
        struct.pack_into("<I", sb, 0, self.INODES)          # inodes_count
        struct.pack_into("<I", sb, 4, self.TOTAL_BLOCKS)    # blocks_count
        struct.pack_into("<I", sb, 20, 1)                   # first_data_block
        struct.pack_into("<I", sb, 24, 0)                   # log_block_size
        struct.pack_into("<I", sb, 32, 8192)                # blocks/group
        struct.pack_into("<I", sb, 40, self.INODES)         # inodes/group
        struct.pack_into("<H", sb, 56, 0xEF53)              # magic
        struct.pack_into("<I", sb, 76, 1)                   # rev_level
        struct.pack_into("<I", sb, 84, 11)                  # first_ino
        struct.pack_into("<H", sb, 88, 128)                 # inode_size
        incompat = 0x02 | (0x40 if self.extents else 0)     # filetype/extents
        struct.pack_into("<I", sb, 96, incompat)
        struct.pack_into("<H", sb, 254, 32)                 # desc_size
        img[BLOCK:BLOCK * 2] = sb
        # Group descriptor (block 2): bitmaps 3/4, inode table 5.
        struct.pack_into("<III", img, 2 * BLOCK, 3, 4, self.INODE_TABLE_BLOCK)
        # Inodes + data.
        for path, node in self.nodes.items():
            raw = self._inode_bytes(path, node)
            off = (self.INODE_TABLE_BLOCK * BLOCK
                   + (node.ino - 1) * 128)
            img[off:off + 128] = raw
            if node.kind == "dir":
                start = node.blocks[0] * BLOCK
                img[start:start + BLOCK] = node.dir_bytes
            elif node.kind == "file":
                for i, blk in enumerate(node.blocks):
                    chunk = node.data[i * BLOCK:(i + 1) * BLOCK]
                    img[blk * BLOCK:blk * BLOCK + len(chunk)] = chunk
                if node.indirect:
                    ptrs = node.blocks[12:]
                    data = b"".join(struct.pack("<I", b) for b in ptrs)
                    img[node.indirect * BLOCK:
                        node.indirect * BLOCK + len(data)] = data
            elif node.kind == "symlink" and node.blocks:
                start = node.blocks[0] * BLOCK
                img[start:start + len(node.target)] = node.target.encode()
        return bytes(img)

    def _inode_bytes(self, path, node):
        raw = bytearray(128)
        if node.kind == "dir":
            mode, size = 0o40755, BLOCK
            links = 2 + sum(
                1 for c in node.children
                if self.nodes[(path.rstrip("/") + "/" + c)
                              if path != "/" else ("/" + c)].kind == "dir")
        elif node.kind == "file":
            mode, size, links = 0o100644, len(node.data), 1
        else:
            mode, size, links = 0o120777, len(node.target), 1
        struct.pack_into("<H", raw, 0, mode)
        struct.pack_into("<I", raw, 4, size)
        struct.pack_into("<H", raw, 26, links)
        nblocks512 = len(node.blocks) * 2 + (2 if node.indirect else 0)
        struct.pack_into("<I", raw, 28, nblocks512)
        block_area = bytearray(60)
        if node.kind == "symlink" and len(node.target) < 60:
            block_area[:len(node.target)] = node.target.encode()
        elif self.extents:
            struct.pack_into("<HHHH", block_area, 0, 0xF30A,
                             1 if node.blocks else 0, 4, 0)
            struct.pack_into("<I", raw, 32, 0x00080000)  # EXTENTS flag
            if node.blocks:
                struct.pack_into("<IHHI", block_area, 12, 0,
                                 len(node.blocks), 0, node.blocks[0])
        else:
            for i, blk in enumerate(node.blocks[:12]):
                struct.pack_into("<I", block_area, i * 4, blk)
            if node.indirect:
                struct.pack_into("<I", block_area, 12 * 4, node.indirect)
        raw[40:100] = block_area
        return bytes(raw)


# ── Minimal FAT16 writer ────────────────────────────────────────────


def build_fat16(kernel_bytes):
    """An 8192-sector FAT16 partition; ZIMAGE in the root dir if given.

    8192 sectors give >4085 data clusters, which is what makes the
    volume FAT16 rather than FAT12 by the cluster-count rule.
    """
    total_sectors = 8192
    fat_sectors = 32
    img = bytearray(total_sectors * SECTOR)
    # Boot sector.
    img[0:3] = b"\xeb\x3c\x90"
    struct.pack_into("<H", img, 11, SECTOR)     # bytes/sector
    img[13] = 1                                  # sectors/cluster
    struct.pack_into("<H", img, 14, 1)           # reserved sectors
    img[16] = 2                                  # FATs
    struct.pack_into("<H", img, 17, 16)          # root entries
    struct.pack_into("<H", img, 19, total_sectors)
    img[21] = 0xF8                               # media
    struct.pack_into("<H", img, 22, fat_sectors)
    img[510:512] = b"\x55\xaa"
    root_dir_sector = 1 + 2 * fat_sectors        # 17
    data_sector = root_dir_sector + 1            # 18
    if kernel_bytes:
        nclusters = (len(kernel_bytes) + SECTOR - 1) // SECTOR
        for fat_base in (1 * SECTOR, (1 + fat_sectors) * SECTOR):
            for i in range(nclusters):
                value = 0xFFFF if i == nclusters - 1 else 2 + i + 1
                struct.pack_into("<H", img, fat_base + (2 + i) * 2, value)
        entry = bytearray(32)
        entry[0:11] = b"ZIMAGE     "
        entry[11] = 0x20
        struct.pack_into("<H", entry, 26, 2)     # first cluster
        struct.pack_into("<I", entry, 28, len(kernel_bytes))
        img[root_dir_sector * SECTOR: root_dir_sector * SECTOR + 32] = entry
        start = data_sector * SECTOR
        img[start:start + len(kernel_bytes)] = kernel_bytes
    return bytes(img)


# ── Whole-image assembly ────────────────────────────────────────────


def build_image(tmp_path, *, kernel=True, flip_rom=False,
                wrong_size=False, name="card.raw"):
    """Assemble the synthetic card image; return (path, fake_db)."""
    # Root filesystem (classic ext2).
    root_fs = Ext2Writer(extents=False)
    written_root = {}
    for full_name, data in ROOT_CONTENTS.items():
        rel = full_name[len("root"):]
        root_fs.add_file(rel, data)
        written_root[rel] = data
    # Games filesystem (extents ext2).
    games_fs = Ext2Writer(extents=True)
    game_bytes = dict(GAME_CONTENTS)
    if flip_rom:
        flipped = bytearray(game_bytes["image.bin"])
        flipped[0] ^= 0xFF
        game_bytes["image.bin"] = bytes(flipped)
    if wrong_size:
        game_bytes["image.bin"] = game_bytes["image.bin"][:-3]
    for fname, data in game_bytes.items():
        games_fs.add_file(f"/{FOLDER}/{fname}", data)
    for rel, data in ASSET_CONTENTS.items():
        games_fs.add_file(f"/{FOLDER}/{rel}", data)
    games_fs.add_symlink(f"/{FOLDER}/latest", "game")

    fat = build_fat16(KERNEL_BYTES if kernel else None)
    root_img = root_fs.render()
    games_img = games_fs.render()

    parts = [  # (type, start_sector, bytes)
        (0x06, 64, fat),
        (0x83, 64 + len(fat) // SECTOR, root_img),
        (0x83, 64 + (len(fat) + len(root_img)) // SECTOR, games_img),
    ]
    total = max(start + len(data) // SECTOR for _t, start, data in parts)
    img = bytearray(total * SECTOR)
    for i, (ptype, start, data) in enumerate(parts):
        img[start * SECTOR:start * SECTOR + len(data)] = data
        entry = struct.pack("<B3sB3sII", 0, b"\x00\x02\x00", ptype,
                            b"\x00\x02\x00", start, len(data) // SECTOR)
        img[446 + i * 16:446 + (i + 1) * 16] = entry
    img[510:512] = b"\x55\xaa"
    path = Path(tmp_path) / name
    path.write_bytes(bytes(img))
    return path, _fake_db()


EXPECTED_ZIP_NAMES = [
    "assets/logo.raw",
    "conagent",
    "game",
    "image.bin",
    "update.hex",
    "root/lib/libc.so.6",
    "root/usr/local/spike/VERSION.txt",
    "root/etc/spike.conf",
    "boot/zImage",
]


# ── Tests ───────────────────────────────────────────────────────────


def test_identify_image(tmp_path):
    path, db = build_image(tmp_path)
    info = identify_image(path, db=db)
    assert info["game_folder"] == FOLDER
    assert info["matched_set"] == SET_NAME
    assert info["candidate_sets"] == [SET_NAME]
    assert info["kernel_found"] is True
    assert info["root_partition_found"] is True
    # 4 top-level game files + 1 asset; the symlink is not a file.
    assert info["game_file_count"] == 5


def test_build_set_success(tmp_path):
    path, db = build_image(tmp_path)
    out_dir = tmp_path / "out"
    result = build_set(path, out_dir, db=db)
    assert result["success"] is True, result
    assert result["set"] == SET_NAME
    assert result["already_present"] is False
    assert result["file_count"] == len(EXPECTED_ZIP_NAMES)
    zip_path = out_dir / f"{SET_NAME}.zip"
    assert Path(result["path"]) == zip_path
    assert zip_path.is_file()
    assert not (out_dir / f"{SET_NAME}.zip.partial").exists()
    with zipfile.ZipFile(zip_path) as zf:
        assert zf.namelist() == EXPECTED_ZIP_NAMES
        assert all(i.compress_type == zipfile.ZIP_STORED
                   for i in zf.infolist())
        assert zf.read("game") == GAME_CONTENTS["game"]
        assert zf.read("root/lib/libc.so.6") == ROOT_CONTENTS[
            "root/lib/libc.so.6"]
        assert zf.read("boot/zImage") == KERNEL_BYTES
    # The symlink in the game tree was skipped, with a note.
    assert any("symlink" in note for note in result["notes"])


def test_built_zip_round_trips_through_spike_service(tmp_path):
    path, db = build_image(tmp_path)
    out_dir = tmp_path / "out"
    result = build_set(path, out_dir, db=db)
    assert result["success"] is True, result
    info = _set_zip_info(out_dir / f"{SET_NAME}.zip")
    # The real VPMU layout does not record the game folder in the
    # entry names, so game_id is None; the version still reads back.
    assert info == (None, VERSION_BYTES.decode().strip())


def test_build_set_crc_failure_leaves_nothing(tmp_path):
    path, db = build_image(tmp_path, flip_rom=True)
    # Identification is by size, so the flipped image still matches…
    assert identify_image(path, db=db)["matched_set"] == SET_NAME
    out_dir = tmp_path / "out"
    result = build_set(path, out_dir, db=db)
    # …but the ROM CRC check fails the build.
    assert result["success"] is False
    assert "mismatch" in (result["error"] or "")
    assert not (out_dir / f"{SET_NAME}.zip").exists()
    assert not (out_dir / f"{SET_NAME}.zip.partial").exists()


def test_build_set_expected_set_mismatch(tmp_path):
    path, db = build_image(tmp_path)
    result = build_set(path, tmp_path / "out", expected_set="other_999h",
                       db=db)
    assert result["success"] is False
    assert "other_999h" in result["error"]
    assert SET_NAME in result["error"]


def test_build_set_already_present(tmp_path):
    path, db = build_image(tmp_path)
    out_dir = tmp_path / "out"
    first = build_set(path, out_dir, db=db)
    assert first["success"] is True, first
    zip_path = out_dir / f"{SET_NAME}.zip"
    before = zip_path.read_bytes()
    mtime = zip_path.stat().st_mtime_ns
    second = build_set(path, out_dir, db=db)
    assert second["already_present"] is True
    assert zip_path.read_bytes() == before
    assert zip_path.stat().st_mtime_ns == mtime


def test_build_set_missing_kernel_is_a_note_not_an_error(tmp_path):
    path, db = build_image(tmp_path, kernel=False)
    assert identify_image(path, db=db)["kernel_found"] is False
    out_dir = tmp_path / "out"
    result = build_set(path, out_dir, db=db)
    assert result["success"] is True, result
    assert any("kernel" in note.lower() for note in result["notes"])
    with zipfile.ZipFile(out_dir / f"{SET_NAME}.zip") as zf:
        assert "boot/zImage" not in zf.namelist()
        assert zf.namelist() == EXPECTED_ZIP_NAMES[:-1]


def test_sizes_not_matching_means_no_set(tmp_path):
    path, db = build_image(tmp_path, wrong_size=True)
    info = identify_image(path, db=db)
    assert info["game_folder"] == FOLDER
    assert info["matched_set"] is None
    result = build_set(path, tmp_path / "out", db=db)
    assert result["success"] is False
    assert result["error"] == "no set for this code version"


def test_expected_image_and_sets_index():
    db = _fake_db()
    assert sets_index(db=db) == [
        {"set": SET_NAME, "folder": FOLDER, "version": "1.00.0",
         "system": "spike2"}]
    info = expected_image(SET_NAME, db=db)
    assert info == {
        "set": SET_NAME,
        "folder": FOLDER,
        "version": "1.00.0",
        "system": "spike2",
        "image_display": "test_game_le-1_00_0.Release.*G.sdcard.raw.zip",
    }
    assert expected_image("nope_000", db=db) is None


def test_ext4_extent_index_unpacks_32bit_leaf_block():
    """Depth>=1 extent index nodes must unpack ei_leaf_lo as 32-bit (>65535)."""
    from backend.services.spike import diskimg

    # Construct a minimal ExtVolume without reading disk, stubbing _read_block.
    vol = object.__new__(diskimg.ExtVolume)
    vol.block_size = 4096
    high_leaf_block = 0x0001_0005  # > 65535 (past 256 MiB in 4 KiB blocks)
    data_block = 0x0002_0010

    # Leaf block (depth=0): header + 1 extent entry pointing to data_block
    leaf_node = bytearray(60)
    struct.pack_into("<HHHH", leaf_node, 0, 0xF30A, 1, 4, 0)
    struct.pack_into("<IHHI", leaf_node, 12, 0, 1, 0, data_block)

    # Root inode.block (depth=1): header + 1 index entry pointing to high_leaf_block
    root_node = bytearray(60)
    struct.pack_into("<HHHH", root_node, 0, 0xF30A, 1, 4, 1)
    struct.pack_into("<IIHH", root_node, 12, 0, high_leaf_block, 0, 0)

    seen_blocks = []

    def fake_read_block(block_no):
        seen_blocks.append(block_no)
        assert block_no == high_leaf_block
        return bytes(leaf_node)

    vol._read_block = fake_read_block
    inode = diskimg.Inode(
        number=12, mode=0o100644, size=4096,
        flags=diskimg._EXT4_EXTENTS_FL, block=bytes(root_node),
    )
    extents = vol._extent_list(inode)
    assert seen_blocks == [high_leaf_block]
    assert extents == [(0, data_block, 1)]


def _stub_ext_volume(block_size=4096):
    """An ExtVolume with no disk behind it (tests stub _read_block)."""
    from backend.services.spike import diskimg

    vol = object.__new__(diskimg.ExtVolume)
    vol.block_size = block_size
    return vol


def test_extent_tree_self_reference_is_a_clean_error():
    """Mega-pass High: an extent index block that references itself
    must terminate with DiskImageError (visited-block set), not fan
    out toward (entries per node) ** depth appends."""
    from backend.services.spike import diskimg

    vol = _stub_ext_volume()
    self_block = 77

    # Index node (used at depth 1): every entry points back at itself.
    index_node = bytearray(vol.block_size)
    struct.pack_into("<HHHH", index_node, 0, 0xF30A, 4, 340, 1)
    for i in range(4):
        struct.pack_into("<IIH", index_node, 12 + i * 12, 0, self_block, 0)

    # Root (depth 2): one index entry pointing at the index node.
    root_node = bytearray(60)
    struct.pack_into("<HHHH", root_node, 0, 0xF30A, 1, 4, 2)
    struct.pack_into("<IIH", root_node, 12, 0, self_block, 0)

    vol._read_block = lambda block_no: bytes(index_node)
    inode = diskimg.Inode(
        number=12, mode=0o100644, size=4096,
        flags=diskimg._EXT4_EXTENTS_FL, block=bytes(root_node),
    )
    with pytest.raises(diskimg.DiskImageError, match="revisits"):
        vol._extent_list(inode)


def test_extent_tree_total_count_is_capped(monkeypatch):
    """The total-extent cap fires even when every block is distinct."""
    from backend.services.spike import diskimg

    monkeypatch.setattr(diskimg, "_MAX_EXTENTS", 10)
    vol = _stub_ext_volume(block_size=1024)

    # Leaf node: 20 extents — over the (test-shrunk) cap of 10.
    leaf_node = bytearray(vol.block_size)
    struct.pack_into("<HHHH", leaf_node, 0, 0xF30A, 20, 84, 0)
    for i in range(20):
        struct.pack_into("<IHHI", leaf_node, 12 + i * 12, i, 1, 0, 500 + i)

    root_node = bytearray(60)
    struct.pack_into("<HHHH", root_node, 0, 0xF30A, 1, 4, 1)
    struct.pack_into("<IIH", root_node, 12, 0, 42, 0)

    vol._read_block = lambda block_no: bytes(leaf_node)
    inode = diskimg.Inode(
        number=12, mode=0o100644, size=4096,
        flags=diskimg._EXT4_EXTENTS_FL, block=bytes(root_node),
    )
    with pytest.raises(diskimg.DiskImageError, match="too many extents"):
        vol._extent_list(inode)


def test_triple_indirect_index_out_of_range_is_a_clean_error():
    """Mega-pass Low: an inode size driving the triple-indirect index
    past the block must raise DiskImageError, not struct.error."""
    from backend.services.spike import diskimg

    vol = _stub_ext_volume(block_size=1024)  # 256 pointers per block
    vol._read_block = lambda block_no: b"\x00" * vol.block_size

    block = bytearray(60)
    struct.pack_into("<I", block, 14 * 4, 9)  # triple-indirect root
    inode = diskimg.Inode(
        number=12, mode=0o100644, size=1 << 30,
        flags=0, block=bytes(block),
    )
    ptrs = vol.block_size // 4
    # First logical block whose triple-indirect index == ptrs (one
    # past the last valid index).
    logical = 12 + ptrs + ptrs * ptrs + ptrs * ptrs * ptrs
    with pytest.raises(diskimg.DiskImageError, match="out of range"):
        vol._classic_block(inode, logical)


def test_ext_resolve_relative_symlink_with_parent_traversal(tmp_path):
    """Relative symlinks containing '..' (e.g. ../lib/libc.so.6) must climb up."""
    from backend.services.spike import diskimg

    path, _db = build_image(tmp_path)
    with diskimg.open_image(path) as img:
        parts = diskimg.partitions(img)
        # Find the root ext partition (contains lib/ and usr/)
        root_vol = None
        for p in parts:
            try:
                v = diskimg.ExtVolume(img, p)
                if {"lib", "usr"} <= {e.name for e in v.list_root()}:
                    root_vol = v
                    break
            except Exception:
                continue
        assert root_vol is not None
        # Direct '..' climbing from /usr/local/../.. back to /lib/libc.so.6
        found = root_vol.resolve("/usr/local/../../lib/libc.so.6")
        assert found is not None
        assert found.kind == "file"
        assert found.read_all() == ROOT_CONTENTS["root/lib/libc.so.6"]


def test_build_set_rejects_path_traversal_set_name(tmp_path):
    path, db = build_image(tmp_path)
    db.SPIKE2_SETS[0]["set"] = "../escape_set"
    out_dir = tmp_path / "out"
    result = build_set(path, out_dir, db=db)
    assert result["success"] is False
    assert "unsafe set name" in (result["error"] or "")
    assert not (tmp_path / "escape_set.zip").exists()
