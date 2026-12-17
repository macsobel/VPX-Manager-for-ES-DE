"""Read-only, pure-stdlib disk image access for Spike SD-card images.

Supports just enough of three on-disk formats to pull files out of a
raw Stern SD-card image:

- MBR partition tables (primary partitions plus EBR chains of logical
  partitions inside an extended partition),
- FAT12/16/32 volumes (root-directory lookup only),
- ext2/3/4 volumes (superblock / group descriptors / inodes, extent
  trees and classic indirect block mapping, linear directories and
  symlink resolution).

Everything is streaming: a :class:`FoundFile` yields its bytes in
block-sized chunks and never loads a whole file into memory.  Holes
(unmapped blocks) read back as zero bytes.

The image itself may be a plain file, or a ``.zip`` whose largest
entry is a raw image (``.raw`` / ``.iso`` / ``.img`` / ``.bin``).  A
ZIP_STORED entry is served as a zero-copy range view over the zip
file; a compressed entry is extracted to a temporary file that is
removed when the image is closed.
"""

import os
import struct
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field

SECTOR_SIZE = 512
_IMAGE_EXTS = (".raw", ".iso", ".img", ".bin")

# Upper bound on one inode's extent count. A real file's extents are
# block runs; even a maximally fragmented multi-GB file stays far
# below this. The cap (with the visited-block set in _extent_list)
# keeps a crafted extent tree from fanning out without limit.
_MAX_EXTENTS = 1_000_000


class DiskImageError(Exception):
    """The image (or a filesystem on it) could not be parsed."""


# ── Found files ─────────────────────────────────────────────────────


class FoundFile:
    """A file located on a volume: ``name``, ``size`` and ``chunks()``.

    ``chunks()`` is a generator yielding the file's bytes in order,
    streaming from the image.  Extra attributes describe the entry for
    callers that need them: ``kind`` ("file" / "dir" / "symlink" /
    "other"), ``inode`` (ext inode number, when known) and
    ``link_target`` (for symlinks).
    """

    __slots__ = ("name", "size", "_chunk_factory", "kind", "inode", "link_target")

    def __init__(self, name, size, chunk_factory, kind="file", inode=None,
                 link_target=None):
        self.name = name
        self.size = size
        self._chunk_factory = chunk_factory
        self.kind = kind
        self.inode = inode
        self.link_target = link_target

    def chunks(self):
        return self._chunk_factory()

    def read_all(self):
        return b"".join(self.chunks())

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"FoundFile({self.name!r}, size={self.size}, kind={self.kind!r})"


# ── Image opening ───────────────────────────────────────────────────


class _ImageView:
    """Random-access read view over (part of) a file object."""

    def __init__(self, fileobj, size, base=0, cleanup_path=None):
        self._f = fileobj
        self.size = size
        self._base = base
        self._cleanup_path = cleanup_path
        self._closed = False

    def read_at(self, offset, length):
        if offset < 0 or length < 0:
            raise ValueError("negative offset/length")
        if length == 0 or offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        self._f.seek(self._base + offset)
        data = self._f.read(length)
        if len(data) < length:  # short read at EOF: zero-pad
            data = data + b"\x00" * (length - len(data))
        return data

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._f.close()
        finally:
            if self._cleanup_path:
                try:
                    os.unlink(self._cleanup_path)
                except OSError:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


@contextmanager
def open_image(path):
    """Open ``path`` as a disk image; yield an object with ``size``
    and ``read_at(offset, length)``.

    Handles a plain image file and a ``.zip`` whose largest entry ends
    in .raw/.iso/.img/.bin (zero-copy view when that entry is stored,
    temporary extraction when it is compressed).
    """
    path = os.fspath(path)
    view = _open_image_view(path)
    try:
        yield view
    finally:
        view.close()


def _open_image_view(path):
    if path.lower().endswith(".zip") and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            candidates = [
                info for info in zf.infolist()
                if not info.is_dir()
                and info.filename.lower().endswith(_IMAGE_EXTS)
            ]
            if candidates:
                info = max(candidates, key=lambda i: i.file_size)
                if info.compress_type == zipfile.ZIP_STORED:
                    f = open(path, "rb")
                    try:
                        data_offset = _zip_stored_data_offset(f, info)
                    except Exception:
                        f.close()
                        raise
                    return _ImageView(f, info.file_size, base=data_offset)
                # Compressed: extract to a temp file, cleaned up on close.
                tmp = tempfile.NamedTemporaryFile(
                    prefix="spike-image-", suffix=".raw", delete=False)
                try:
                    with zf.open(info) as src:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            tmp.write(chunk)
                    tmp.close()
                    f = open(tmp.name, "rb")
                    return _ImageView(f, info.file_size,
                                      cleanup_path=tmp.name)
                except Exception:
                    tmp.close()
                    try:
                        os.unlink(tmp.name)
                    except OSError:
                        pass
                    raise
    f = open(path, "rb")
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(0)
    return _ImageView(f, size)


def _zip_stored_data_offset(fileobj, info):
    """Byte offset of a stored zip entry's data within the zip file."""
    fileobj.seek(info.header_offset)
    header = fileobj.read(30)
    if len(header) < 30 or header[:4] != b"PK\x03\x04":
        raise DiskImageError("bad zip local header")
    name_len, extra_len = struct.unpack_from("<HH", header, 26)
    return info.header_offset + 30 + name_len + extra_len


# ── MBR partitions ──────────────────────────────────────────────────


@dataclass
class Partition:
    start_sector: int
    sector_count: int
    type: int
    logical: bool = False
    index: int = 0

    def __getitem__(self, key):  # dict-style access for convenience
        return getattr(self, key)

    @property
    def start_byte(self):
        return self.start_sector * SECTOR_SIZE

    @property
    def size_bytes(self):
        return self.sector_count * SECTOR_SIZE


def _mbr_entries(image, sector_offset):
    """The four 16-byte partition entries of the MBR/EBR at a sector."""
    data = image.read_at(sector_offset * SECTOR_SIZE, SECTOR_SIZE)
    if len(data) < SECTOR_SIZE or data[510:512] != b"\x55\xaa":
        return None
    entries = []
    for i in range(4):
        e = data[446 + i * 16: 446 + (i + 1) * 16]
        ptype = e[4]
        start, count = struct.unpack_from("<II", e, 8)
        entries.append((ptype, start, count))
    return entries


def partitions(image, sector_size=SECTOR_SIZE):
    """Parse the MBR (and any EBR chain) of ``image``.

    Returns a list of :class:`Partition` in table order; extended
    partitions themselves are not returned, their logical partitions
    are (marked ``logical=True``).
    """
    if sector_size != SECTOR_SIZE:
        # All offsets below are computed against the module constant;
        # honour a caller override by temporarily rebasing.
        raise ValueError("only 512-byte sectors are supported")
    entries = _mbr_entries(image, 0)
    if entries is None:
        return []
    result = []
    extended = []
    for ptype, start, count in entries:
        if ptype == 0 or count == 0:
            continue
        if ptype in (0x05, 0x0F, 0x85):
            extended.append((start, count))
            continue
        result.append(Partition(start, count, ptype, index=len(result)))
    for ext_start, _ext_count in extended:
        seen = set()
        ebr_sector = ext_start
        while ebr_sector not in seen:
            seen.add(ebr_sector)
            ebr_entries = _mbr_entries(image, ebr_sector)
            if ebr_entries is None:
                break
            ptype, rel_start, count = ebr_entries[0]
            if ptype != 0 and count:
                result.append(Partition(ebr_sector + rel_start, count,
                                        ptype, logical=True,
                                        index=len(result)))
            if len(ebr_entries) < 2:
                break
            next_type, next_rel, _ = ebr_entries[1]
            if next_type not in (0x05, 0x0F, 0x85) or next_rel == 0:
                break
            ebr_sector = ext_start + next_rel
    return result


def _part_offset(partition):
    if isinstance(partition, dict):
        return partition["start_sector"] * SECTOR_SIZE
    return partition.start_sector * SECTOR_SIZE


def _part_size(partition):
    if isinstance(partition, dict):
        return partition["sector_count"] * SECTOR_SIZE
    return partition.sector_count * SECTOR_SIZE


# ── FAT volumes ─────────────────────────────────────────────────────


class FatVolume:
    """A FAT12/16/32 volume; root-directory file lookup."""

    def __init__(self, image, partition):
        self.image = image
        self.partition = partition
        self.base = _part_offset(partition)
        boot = image.read_at(self.base, SECTOR_SIZE)
        if len(boot) < 62:
            raise DiskImageError("short FAT boot sector")
        (self.bytes_per_sector,) = struct.unpack_from("<H", boot, 11)
        self.sectors_per_cluster = boot[13]
        (self.reserved_sectors,) = struct.unpack_from("<H", boot, 14)
        self.num_fats = boot[16]
        (self.root_entry_count,) = struct.unpack_from("<H", boot, 17)
        (total16,) = struct.unpack_from("<H", boot, 19)
        (fat_size16,) = struct.unpack_from("<H", boot, 22)
        (total32,) = struct.unpack_from("<I", boot, 32)
        (fat_size32,) = struct.unpack_from("<I", boot, 36)
        (self.root_cluster,) = struct.unpack_from("<I", boot, 44)
        if self.bytes_per_sector not in (512, 1024, 2048, 4096):
            raise DiskImageError("implausible FAT bytes/sector")
        if (self.sectors_per_cluster == 0
                or self.sectors_per_cluster & (self.sectors_per_cluster - 1)):
            raise DiskImageError("implausible FAT sectors/cluster")
        if self.reserved_sectors == 0 or self.num_fats == 0:
            raise DiskImageError("implausible FAT layout")
        self.fat_size = fat_size16 or fat_size32
        total = total16 or total32
        if self.fat_size == 0 or total == 0:
            raise DiskImageError("implausible FAT sizes")
        self.cluster_size = self.bytes_per_sector * self.sectors_per_cluster
        self.fat_offset = self.base + self.reserved_sectors * self.bytes_per_sector
        self.root_dir_offset = (
            self.fat_offset + self.num_fats * self.fat_size * self.bytes_per_sector)
        self.root_dir_bytes = self.root_entry_count * 32
        self.data_offset = self.root_dir_offset + self.root_dir_bytes
        root_dir_sectors = (
            (self.root_dir_bytes + self.bytes_per_sector - 1)
            // self.bytes_per_sector
        )
        data_sectors = (total - (self.reserved_sectors
                                 + self.num_fats * self.fat_size)
                        - root_dir_sectors)
        if data_sectors < 0:
            raise DiskImageError("implausible FAT data region")
        self.cluster_count = data_sectors // self.sectors_per_cluster
        if self.cluster_count < 4085:
            self.fat_bits = 12
        elif self.cluster_count < 65525:
            self.fat_bits = 16
        else:
            self.fat_bits = 32
        self.is_fat32 = self.fat_bits == 32

    # -- FAT table ---------------------------------------------------

    def _fat_entry(self, cluster):
        if self.fat_bits == 12:
            off = self.fat_offset + cluster + cluster // 2
            raw = self.image.read_at(off, 2)
            if len(raw) < 2:
                return 0xFFF
            (val,) = struct.unpack("<H", raw)
            return (val >> 4) if cluster & 1 else (val & 0x0FFF)
        if self.fat_bits == 16:
            off = self.fat_offset + cluster * 2
            raw = self.image.read_at(off, 2)
            if len(raw) < 2:
                return 0xFFFF
            (val,) = struct.unpack("<H", raw)
            return val
        off = self.fat_offset + cluster * 4
        raw = self.image.read_at(off, 4)
        if len(raw) < 4:
            return 0x0FFFFFFF
        (val,) = struct.unpack("<I", raw)
        return val & 0x0FFFFFFF

    def _eoc(self, value):
        if self.fat_bits == 12:
            return value >= 0xFF8
        if self.fat_bits == 16:
            return value >= 0xFFF8
        return value >= 0x0FFFFFF8

    def _cluster_offset(self, cluster):
        return self.data_offset + (cluster - 2) * self.cluster_size

    def _chain(self, first_cluster):
        seen = set()
        cluster = first_cluster
        while 2 <= cluster < 0x0FFFFFF8 and cluster not in seen:
            if self.fat_bits == 12 and cluster >= 0xFF8:
                break
            if self.fat_bits == 16 and cluster >= 0xFFF8:
                break
            seen.add(cluster)
            yield cluster
            nxt = self._fat_entry(cluster)
            if self._eoc(nxt):
                break
            cluster = nxt

    # -- directories / files -----------------------------------------

    def _root_dir_chunks(self):
        if not self.is_fat32:
            remaining = self.root_dir_bytes
            offset = self.root_dir_offset
            while remaining > 0:
                step = min(remaining, self.cluster_size)
                yield self.image.read_at(offset, step)
                offset += step
                remaining -= step
        else:
            for cluster in self._chain(self.root_cluster):
                yield self.image.read_at(
                    self._cluster_offset(cluster), self.cluster_size)

    def _root_entries(self):
        for chunk in self._root_dir_chunks():
            for off in range(0, len(chunk) - 31, 32):
                entry = chunk[off:off + 32]
                if entry[0] == 0x00:
                    return
                yield entry

    def find_root_file(self, name11):
        """Find a root-directory file by its raw 11-byte 8.3 name."""
        if len(name11) != 11:
            raise ValueError("name11 must be exactly 11 bytes")
        for entry in self._root_entries():
            if entry[0] == 0xE5:  # deleted
                continue
            attr = entry[11]
            if attr == 0x0F or attr & 0x08:  # LFN entry / volume label
                continue
            if entry[0:11] != name11:
                continue
            (cluster_hi,) = struct.unpack_from("<H", entry, 20)
            (cluster_lo,) = struct.unpack_from("<H", entry, 26)
            first_cluster = (
                ((cluster_hi << 16) | cluster_lo) if self.is_fat32 else cluster_lo
            )
            (size,) = struct.unpack_from("<I", entry, 28)
            display = entry[0:11].decode("ascii", "replace")
            return FoundFile(display, size,
                             lambda fc=first_cluster, sz=size:
                             self._file_chunks(fc, sz))
        return None

    def _file_chunks(self, first_cluster, size):
        remaining = size
        for cluster in self._chain(first_cluster):
            if remaining <= 0:
                break
            data = self.image.read_at(
                self._cluster_offset(cluster), self.cluster_size)
            yield data[:remaining]
            remaining -= len(data)
        if remaining > 0:  # short chain: pad with zeros
            yield b"\x00" * remaining


# ── ext2/3/4 volumes ────────────────────────────────────────────────

_S_IFMT = 0o170000
_S_IFREG = 0o100000
_S_IFDIR = 0o040000
_S_IFLNK = 0o120000
_EXT4_EXTENTS_FL = 0x00080000
_EXT4_FEATURE_INCOMPAT_EXTENTS = 0x0040
_EXT4_FEATURE_INCOMPAT_64BIT = 0x0080
_EXT4_FEATURE_INCOMPAT_FILETYPE = 0x0002


@dataclass
class Inode:
    number: int
    mode: int
    size: int
    flags: int
    block: bytes
    links_count: int = 1
    blocks_count: int = 0  # i_blocks, in 512-byte units
    file_acl: int = 0      # i_file_acl_lo (external xattr block)

    @property
    def is_reg(self):
        return self.mode & _S_IFMT == _S_IFREG

    @property
    def is_dir(self):
        return self.mode & _S_IFMT == _S_IFDIR

    @property
    def is_symlink(self):
        return self.mode & _S_IFMT == _S_IFLNK


@dataclass
class DirEntry:
    name: str
    inode: int
    file_type: int = 0  # ext2 filetype byte; 0 when not stored


class ExtVolume:
    """A read-only ext2/3/4 volume."""

    def __init__(self, image, partition):
        self.image = image
        self.partition = partition
        self.base = _part_offset(partition)
        sb = image.read_at(self.base + 1024, 1024)
        if len(sb) < 1024:
            raise DiskImageError("short ext superblock")
        (magic,) = struct.unpack_from("<H", sb, 56)
        if magic != 0xEF53:
            raise DiskImageError("not an ext filesystem")
        (log_block_size,) = struct.unpack_from("<I", sb, 24)
        if log_block_size > 6:
            raise DiskImageError(f"implausible ext log_block_size {log_block_size}")
        self.block_size = 1024 << log_block_size
        (self.blocks_per_group,) = struct.unpack_from("<I", sb, 32)
        (self.inodes_per_group,) = struct.unpack_from("<I", sb, 40)
        if self.blocks_per_group == 0 or self.inodes_per_group == 0:
            raise DiskImageError("implausible ext group geometry")
        (rev_level,) = struct.unpack_from("<I", sb, 76)
        self.inode_size = 128
        if rev_level >= 1:
            (self.inode_size,) = struct.unpack_from("<H", sb, 88)
            if self.inode_size < 128:
                self.inode_size = 128
        (self.feature_compat,) = struct.unpack_from("<I", sb, 92)
        (self.feature_incompat,) = struct.unpack_from("<I", sb, 96)
        (self.feature_ro_compat,) = struct.unpack_from("<I", sb, 100)
        self.has_64bit = bool(self.feature_incompat
                              & _EXT4_FEATURE_INCOMPAT_64BIT)
        self.desc_size = 32
        if self.has_64bit:
            (desc_size,) = struct.unpack_from("<H", sb, 254)
            if desc_size >= 32:
                self.desc_size = desc_size
        # Group descriptor table starts in the block after the superblock.
        if self.block_size == 1024:
            self._gdt_offset = self.base + 2 * self.block_size
        else:
            self._gdt_offset = self.base + self.block_size
        self._block_cache = {}
        # Validate the root inode exists.
        self._root_inode = self.read_inode(2)

    # -- low-level reads ----------------------------------------------

    def _read_block(self, block_no):
        if block_no == 0:
            return b"\x00" * self.block_size
        cached = self._block_cache.get(block_no)
        if cached is not None:
            return cached
        data = self.image.read_at(self.base + block_no * self.block_size,
                                  self.block_size)
        if len(self._block_cache) < 256:
            self._block_cache[block_no] = data
        return data

    def _group_desc(self, group):
        off = self._gdt_offset + group * self.desc_size
        raw = self.image.read_at(off, self.desc_size)
        (table_lo,) = struct.unpack_from("<I", raw, 8)
        table = table_lo
        if self.desc_size >= 64:
            (table_hi,) = struct.unpack_from("<I", raw, 40)
            table |= table_hi << 32
        return table

    # -- inodes --------------------------------------------------------

    def read_inode(self, number):
        if number < 1:
            raise DiskImageError(f"bad inode {number}")
        group = (number - 1) // self.inodes_per_group
        index = (number - 1) % self.inodes_per_group
        table_block = self._group_desc(group)
        offset = (self.base + table_block * self.block_size
                  + index * self.inode_size)
        raw = self.image.read_at(offset, self.inode_size)
        if len(raw) < 128:
            raise DiskImageError(f"short inode {number}")
        (mode,) = struct.unpack_from("<H", raw, 0)
        (size_lo,) = struct.unpack_from("<I", raw, 4)
        (links_count,) = struct.unpack_from("<H", raw, 26)
        (blocks_lo,) = struct.unpack_from("<I", raw, 28)
        (flags,) = struct.unpack_from("<I", raw, 32)
        block = raw[40:100]
        (file_acl,) = struct.unpack_from("<I", raw, 104)
        size = size_lo
        if mode & _S_IFMT == _S_IFREG and self.inode_size >= 112:
            (size_hi,) = struct.unpack_from("<I", raw, 108)
            size |= size_hi << 32
        return Inode(number=number, mode=mode, size=size, flags=flags,
                     block=block, links_count=links_count,
                     blocks_count=blocks_lo, file_acl=file_acl)

    # -- block mapping ---------------------------------------------------

    def _extent_list(self, inode):
        """Sorted [(logical, physical, length)] for an extents inode."""
        result = []
        # Index/leaf blocks already visited, like the `seen` sets the
        # EBR and FAT chain walkers keep: a crafted tree whose index
        # block references itself (or repeats a block) would
        # otherwise fan out toward (entries per node) ** depth leaf
        # appends and exhaust memory.
        seen_blocks = set()

        def walk(node_bytes, depth, is_block):
            if len(node_bytes) < 12:
                raise DiskImageError("short extent header")
            magic, count = struct.unpack_from("<HH", node_bytes, 0)
            if magic != 0xF30A:
                raise DiskImageError("bad extent header")
            if 12 + count * 12 > len(node_bytes):
                raise DiskImageError("extent count exceeds node size")
            if depth == 0:
                for i in range(count):
                    ee_block, ee_len, ee_hi, ee_lo = struct.unpack_from(
                        "<IHHI", node_bytes, 12 + i * 12)
                    phys = ee_lo | (ee_hi << 32)
                    if ee_len > 32768:  # uninitialised extent: a hole
                        result.append((ee_block, 0, ee_len - 32768))
                    else:
                        result.append((ee_block, phys, ee_len))
                    if len(result) > _MAX_EXTENTS:
                        raise DiskImageError("extent tree has too many extents")
            else:
                for i in range(count):
                    _ei_block, leaf_lo, leaf_hi = struct.unpack_from(
                        "<IIH", node_bytes, 12 + i * 12)
                    leaf = leaf_lo | (leaf_hi << 32)
                    if leaf in seen_blocks:
                        raise DiskImageError(
                            "extent tree revisits a block (cycle in the tree)")
                    seen_blocks.add(leaf)
                    walk(self._read_block(leaf), depth - 1, True)

        _magic, _count, _max, depth = struct.unpack_from(
            "<HHHH", inode.block, 0)
        if depth > 5:
            raise DiskImageError("extent tree too deep")
        walk(inode.block, depth, False)
        result.sort()
        return result

    def _classic_block(self, inode, logical):
        """Physical block for a logical block via indirect mapping."""
        ptrs_per_block = self.block_size // 4

        def ptr(block_no, idx):
            # Validate before unpacking: a crafted inode size can
            # drive the indirect index past the block (the
            # triple-indirect index especially), and unpacking there
            # would raise struct.error instead of DiskImageError.
            if idx < 0 or idx >= ptrs_per_block:
                raise DiskImageError("indirect block index out of range")
            data = self._read_block(block_no)
            if (idx + 1) * 4 > len(data):
                raise DiskImageError("short indirect block")
            (val,) = struct.unpack_from("<I", data, idx * 4)
            return val

        direct = struct.unpack_from("<15I", inode.block, 0)
        if logical < 12:
            return direct[logical]
        logical -= 12
        if logical < ptrs_per_block:
            if direct[12] == 0:
                return 0
            return ptr(direct[12], logical)
        logical -= ptrs_per_block
        if logical < ptrs_per_block * ptrs_per_block:
            if direct[13] == 0:
                return 0
            inner = ptr(direct[13], logical // ptrs_per_block)
            if inner == 0:
                return 0
            return ptr(inner, logical % ptrs_per_block)
        logical -= ptrs_per_block * ptrs_per_block
        if direct[14] == 0:
            return 0
        outer = ptr(direct[14],
                    logical // (ptrs_per_block * ptrs_per_block))
        if outer == 0:
            return 0
        inner = ptr(outer, (logical // ptrs_per_block) % ptrs_per_block)
        if inner == 0:
            return 0
        return ptr(inner, logical % ptrs_per_block)

    def _block_numbers(self, inode):
        """Yield the physical block number (0 = hole) per logical block."""
        nblocks = (inode.size + self.block_size - 1) // self.block_size
        if inode.flags & _EXT4_EXTENTS_FL:
            extents = self._extent_list(inode)
            idx = 0
            for logical in range(nblocks):
                while (idx < len(extents)
                       and extents[idx][0] + extents[idx][2] <= logical):
                    idx += 1
                if idx < len(extents):
                    start, phys, length = extents[idx]
                    if start <= logical < start + length:
                        yield 0 if phys == 0 else phys + (logical - start)
                        continue
                yield 0
        else:
            for logical in range(nblocks):
                yield self._classic_block(inode, logical)

    def _inode_chunks(self, inode):
        remaining = inode.size
        for phys in self._block_numbers(inode):
            if remaining <= 0:
                break
            if phys == 0:
                data = b"\x00" * self.block_size
            else:
                data = self._read_block(phys)
            yield data[:remaining]
            remaining -= len(data)

    def _found(self, name, inode):
        kind = ("file" if inode.is_reg else
                "dir" if inode.is_dir else
                "symlink" if inode.is_symlink else "other")
        target = self._symlink_target(inode) if inode.is_symlink else None
        return FoundFile(name, inode.size,
                         lambda ino=inode: self._inode_chunks(ino),
                         kind=kind, inode=inode.number,
                         link_target=target)

    # -- directories -----------------------------------------------------

    def _raw_dir_entries(self, inode_number):
        """All directory entries of an inode, including '.' and '..'."""
        inode = self.read_inode(inode_number)
        if not inode.is_dir:
            raise DiskImageError(f"inode {inode_number} is not a directory")
        entries = []
        has_filetype = bool(self.feature_incompat
                            & _EXT4_FEATURE_INCOMPAT_FILETYPE)
        for phys in self._block_numbers(inode):
            if phys == 0:
                continue
            block = self._read_block(phys)
            offset = 0
            while offset + 8 <= self.block_size:
                ino, rec_len = struct.unpack_from("<IH", block, offset)
                if rec_len < 8 or rec_len % 4:
                    break
                if ino != 0:
                    if has_filetype:
                        name_len = block[offset + 6]
                        file_type = block[offset + 7]
                    else:
                        (name_len,) = struct.unpack_from(
                            "<H", block, offset + 6)
                        file_type = 0
                    raw_name = block[offset + 8: offset + 8 + name_len]
                    name = raw_name.decode("utf-8", "surrogateescape")
                    entries.append(DirEntry(name, ino, file_type))
                offset += rec_len
        return entries

    def list_dir(self, inode_number):
        """Directory entries of an inode, in on-disk order."""
        return [
            e for e in self._raw_dir_entries(inode_number)
            if e.name not in (".", "..")
        ]

    def _parent_inode(self, dir_inode):
        """Parent inode number via on-disk '..' entry, or None."""
        for entry in self._raw_dir_entries(dir_inode):
            if entry.name == "..":
                return entry.inode
        return None

    def list_root(self):
        return self.list_dir(2)

    # -- symlinks / path resolution ---------------------------------------

    def _symlink_target(self, inode):
        ea_blocks = (self.block_size >> 9) if inode.file_acl else 0
        if inode.size <= 60 and inode.blocks_count <= ea_blocks:
            # Fast symlink: the target is stored in the i_block area
            # and the inode has no data blocks allocated (besides an
            # optional external xattr block).
            return inode.block[:inode.size].decode(
                "utf-8", "surrogateescape")
        # Slow symlink: the target is the file's data.
        data = b"".join(self._inode_chunks(inode))
        return data[:inode.size].decode("utf-8", "surrogateescape")

    def resolve(self, path, follow_final=True):
        """Resolve ``path`` to a :class:`FoundFile`, or None.

        Symlinks are followed (at most 8 hops), including a symlink in
        the final component when ``follow_final`` is true.
        """
        parts = [p for p in str(path).split("/") if p not in ("", ".")]
        return self._resolve_parts(parts, hops=0, follow_final=follow_final,
                                   dir_stack=[2])

    def _resolve_parts(self, parts, hops, follow_final, dir_stack=None):
        if hops > 8:
            return None
        stack = list(dir_stack) if dir_stack else [2]
        i = 0
        while i < len(parts):
            comp = parts[i]
            current_dir = stack[-1]
            if comp == "..":
                if len(stack) > 1:
                    stack.pop()
                else:
                    parent = self._parent_inode(current_dir)
                    if parent is not None and parent >= 1:
                        stack[-1] = parent
                i += 1
                continue
            match = None
            for entry in self.list_dir(current_dir):
                if entry.name == comp:
                    match = entry
                    break
            if match is None:
                return None
            inode = self.read_inode(match.inode)
            is_final = i == len(parts) - 1
            if inode.is_symlink and (follow_final or not is_final):
                target = self._symlink_target(inode)
                if target is None:
                    return None
                rest = parts[i + 1:]
                target_parts = [p for p in target.split("/")
                                if p not in ("", ".")]
                new_parts = target_parts + rest
                new_stack = [2] if target.startswith("/") else list(stack)
                return self._resolve_parts(new_parts, hops + 1,
                                           follow_final,
                                           dir_stack=new_stack)
            if is_final:
                return self._found(comp, inode)
            if not inode.is_dir:
                return None
            stack.append(inode.number)
            i += 1
        # Path named a directory (or was empty): the root / current dir.
        current_dir = stack[-1]
        inode = self.read_inode(current_dir)
        return self._found(parts[-1] if parts else "/", inode)

    # -- recursive walking -------------------------------------------------

    def walk(self, inode_number=None):
        """Yield (relpath, FoundFile) for every regular file under a
        directory inode (default: the root), in directory order.
        Symlinks are not followed.
        """
        if inode_number is None:
            inode_number = 2
        yield from self._walk(inode_number, "", set())

    def _walk(self, dir_inode, prefix, visited=None):
        if visited is None:
            visited = set()
        if dir_inode in visited:
            return
        visited.add(dir_inode)
        for entry in self.list_dir(dir_inode):
            inode = self.read_inode(entry.inode)
            rel = f"{prefix}{entry.name}"
            if inode.is_dir:
                yield from self._walk(entry.inode, rel + "/", visited)
            elif inode.is_reg:
                yield rel, self._found(entry.name, inode)
