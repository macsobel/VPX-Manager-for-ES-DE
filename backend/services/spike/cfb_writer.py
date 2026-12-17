"""Pure-Python MS-CFB v3 (OLE2 Compound File) writer for patching ``.vpx`` files.

Upstream ``vpmu_patcher/upstream/vpxfile.py`` relies on Windows-only
``pywin32`` (``pythoncom.StgOpenStorage``) to rewrite compound ``.vpx``
files. This module provides a cross-platform drop-in replacement for
``vpxfile.write_patched`` so VPX Manager can convert Stern Spike tables
natively on macOS and Linux (as well as Windows) without modifying the
vendored ``vpmu_patcher`` package.

The writer produces a strictly compliant MS-CFB Version 3 file:
- 512-byte regular sectors, 64-byte mini-sectors (4096-byte cutoff)
- Full FAT and DIFAT chaining (supports multi-hundred-MB tables)
- Valid Red-Black directory trees ordered by MS-CFB's (length, upper) rule
- Streams data sequentially from the source ``.vpx`` without loading the
  entire table into memory.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

import olefile

_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
_SECTOR_SIZE = 512
_MINI_SECTOR_SIZE = 64
_MINI_CUTOFF = 4096

_FREESECT = 0xFFFFFFFF
_ENDOFCHAIN = 0xFFFFFFFE
_FATSECT = 0xFFFFFFFD
_DIFSECT = 0xFFFFFFFC
_NOSTREAM = 0xFFFFFFFF

_STGTY_EMPTY = 0
_STGTY_STORAGE = 1
_STGTY_STREAM = 2
_STGTY_ROOT = 5

_COLOR_RED = 0
_COLOR_BLACK = 1


def _cfb_sort_key(name: str) -> tuple[int, str]:
    """MS-CFB sibling ordering: UTF-16LE code-unit length first, then uppercase."""
    u16_len = len(name.encode("utf-16-le")) // 2
    return (u16_len, name.upper())


class _DirNode:
    __slots__ = (
        "name",
        "obj_type",
        "children",
        "size",
        "reader",
        "dir_id",
        "left_id",
        "right_id",
        "child_id",
        "color",
        "start_sector",
    )

    def __init__(self, name: str, obj_type: int, size: int = 0, reader=None):
        self.name = name
        self.obj_type = obj_type
        self.children: dict[str, _DirNode] = {}
        self.size = size
        self.reader = reader
        self.dir_id = _NOSTREAM
        self.left_id = _NOSTREAM
        self.right_id = _NOSTREAM
        self.child_id = _NOSTREAM
        self.color = _COLOR_BLACK
        self.start_sector = _ENDOFCHAIN if obj_type == _STGTY_STREAM else 0


def _build_rbtree(nodes: list[_DirNode]) -> int:
    """Link ``nodes`` (pre-sorted by ``_cfb_sort_key``) as a valid Red-Black tree.

    Returns the ``dir_id`` of the subtree root (or ``_NOSTREAM`` if empty).
    All levels except the deepest incomplete level are colored black; the
    deepest incomplete level is colored red so every root-to-leaf path has
    identical black height and no red node has a red child.
    """
    n = len(nodes)
    if n == 0:
        return _NOSTREAM
    # Deepest level index of a balanced BST of size n: floor(log2(n))
    max_depth = n.bit_length() - 1
    is_perfect = (n & (n + 1)) == 0

    def link(lo: int, hi: int, depth: int) -> int:
        if lo > hi:
            return _NOSTREAM
        mid = (lo + hi) // 2
        node = nodes[mid]
        node.color = (
            _COLOR_RED
            if (not is_perfect and depth == max_depth and depth > 0)
            else _COLOR_BLACK
        )
        node.left_id = link(lo, mid - 1, depth + 1)
        node.right_id = link(mid + 1, hi, depth + 1)
        return node.dir_id

    return link(0, n - 1, 0)


def _pack_dir_entry(node: _DirNode | None) -> bytes:
    """Serialize one 128-byte MS-CFB directory entry."""
    if node is None:
        return b"\x00" * 128
    encoded = node.name.encode("utf-16-le") + b"\x00\x00"
    if len(encoded) > 64:
        raise ValueError(f"CFB entry name too long: {node.name!r}")
    name_buf = encoded.ljust(64, b"\x00")
    entry = struct.pack(
        "<64sHBBIII16sIQQIQ",
        name_buf,
        len(encoded),
        node.obj_type,
        node.color,
        node.left_id,
        node.right_id,
        node.child_id,
        b"\x00" * 16,  # CLSID
        0,             # state bits
        0,             # creation time
        0,             # modified time
        node.start_sector,
        node.size,
    )
    assert len(entry) == 128
    return entry


def write_cfb(
    dst_path: str | os.PathLike,
    storages: list[tuple[str, ...]],
    streams: list[tuple[tuple[str, ...], int, object]],
) -> None:
    """Write a complete MS-CFB v3 file to ``dst_path``.

    - ``storages``: list of path tuples, e.g. ``[("GameStg",), ("TableInfo",)]``.
    - ``streams``: list of ``(path_tuple, byte_size, reader_callable)`` where
      ``reader_callable()`` returns the stream's ``bytes``.
    """
    root = _DirNode("Root Entry", _STGTY_ROOT)

    def ensure_storage(parts: tuple[str, ...]) -> _DirNode:
        cur = root
        for part in parts:
            nxt = cur.children.get(part)
            if nxt is None:
                nxt = _DirNode(part, _STGTY_STORAGE)
                cur.children[part] = nxt
            cur = nxt
        return cur

    for stg_path in storages:
        if stg_path:
            ensure_storage(tuple(stg_path))

    for st_path, size, reader in streams:
        parent = ensure_storage(tuple(st_path[:-1]))
        name = st_path[-1]
        parent.children[name] = _DirNode(name, _STGTY_STREAM, size=size, reader=reader)

    # Assign directory IDs in deterministic breadth-first order.
    all_nodes: list[_DirNode] = [root]
    root.dir_id = 0
    queue = [root]
    while queue:
        cur = queue.pop(0)
        sorted_children = sorted(
            cur.children.values(), key=lambda nd: _cfb_sort_key(nd.name)
        )
        for ch in sorted_children:
            ch.dir_id = len(all_nodes)
            all_nodes.append(ch)
            if ch.obj_type == _STGTY_STORAGE:
                queue.append(ch)
        cur.child_id = _build_rbtree(sorted_children)

    # Partition streams into mini (<4096 bytes) and regular (>=4096 bytes).
    mini_nodes: list[_DirNode] = []
    big_nodes: list[_DirNode] = []
    for node in all_nodes:
        if node.obj_type != _STGTY_STREAM:
            continue
        if node.size == 0:
            node.start_sector = _ENDOFCHAIN
        elif node.size < _MINI_CUTOFF:
            mini_nodes.append(node)
        else:
            big_nodes.append(node)

    # 1. MiniFAT layout
    minifat: list[int] = []
    for node in mini_nodes:
        n_mini = (node.size + _MINI_SECTOR_SIZE - 1) // _MINI_SECTOR_SIZE
        start = len(minifat)
        node.start_sector = start
        for i in range(n_mini - 1):
            minifat.append(start + i + 1)
        minifat.append(_ENDOFCHAIN)

    total_mini_bytes = len(minifat) * _MINI_SECTOR_SIZE
    mini_container_sectors = (
        (total_mini_bytes + _SECTOR_SIZE - 1) // _SECTOR_SIZE
        if total_mini_bytes > 0
        else 0
    )
    num_minifat = (len(minifat) + 127) // 128 if minifat else 0

    # 2. Regular FAT layout (all data/dir/minifat sectors first)
    fat: list[int] = []

    def alloc_chain(count: int) -> int:
        if count == 0:
            return _ENDOFCHAIN
        start = len(fat)
        for i in range(count - 1):
            fat.append(start + i + 1)
        fat.append(_ENDOFCHAIN)
        return start

    if mini_container_sectors > 0:
        root.start_sector = alloc_chain(mini_container_sectors)
        root.size = total_mini_bytes
    else:
        root.start_sector = _ENDOFCHAIN
        root.size = 0

    for node in big_nodes:
        n_sec = (node.size + _SECTOR_SIZE - 1) // _SECTOR_SIZE
        node.start_sector = alloc_chain(n_sec)

    num_dir_sectors = (len(all_nodes) + 3) // 4
    first_dir_sector = alloc_chain(num_dir_sectors)

    first_minifat_sector = alloc_chain(num_minifat) if num_minifat > 0 else _ENDOFCHAIN

    # Fixed-point solve for FAT + DIFAT sector counts.
    base_sectors = len(fat)
    num_fat = 1
    num_difat = 0
    while True:
        total_sectors = base_sectors + num_fat + num_difat
        need_fat = max(1, (total_sectors + 127) // 128)
        need_difat = 0 if need_fat <= 109 else ((need_fat - 109) + 126) // 127
        if need_fat == num_fat and need_difat == num_difat:
            break
        num_fat, num_difat = need_fat, need_difat

    fat_sector_ids = list(range(base_sectors, base_sectors + num_fat))
    difat_sector_ids = list(
        range(base_sectors + num_fat, base_sectors + num_fat + num_difat)
    )
    fat.extend([_FATSECT] * num_fat)
    fat.extend([_DIFSECT] * num_difat)
    while len(fat) < num_fat * 128:
        fat.append(_FREESECT)

    first_difat_sector = difat_sector_ids[0] if difat_sector_ids else _ENDOFCHAIN

    # 3. Build 512-byte header
    header_difat = (fat_sector_ids[:109] + [_FREESECT] * 109)[:109]
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII109I",
        _MAGIC,
        b"\x00" * 16,     # CLSID
        0x003E,           # MinorVersion
        0x0003,           # MajorVersion (v3)
        0xFFFE,           # ByteOrder (LE)
        9,                # SectorShift (512)
        6,                # MiniSectorShift (64)
        b"\x00" * 6,      # Reserved
        0,                # NumberOfDirectorySectors (0 for v3)
        num_fat,
        first_dir_sector,
        0,                # TransactionSignatureNumber
        _MINI_CUTOFF,
        first_minifat_sector,
        num_minifat,
        first_difat_sector,
        num_difat,
        *header_difat,
    )
    assert len(header) == _SECTOR_SIZE

    # 4. Write file sequentially
    with open(dst_path, "wb") as out:
        out.write(header)

        # Mini-stream container
        if mini_container_sectors > 0:
            written_mini = 0
            for node in mini_nodes:
                data = node.reader()
                if len(data) != node.size:
                    raise IOError(
                        f"stream {node.name!r} size mismatch: {len(data)} != {node.size}"
                    )
                out.write(data)
                pad = (-len(data)) % _MINI_SECTOR_SIZE
                if pad:
                    out.write(b"\x00" * pad)
                written_mini += len(data) + pad
            container_pad = mini_container_sectors * _SECTOR_SIZE - written_mini
            if container_pad:
                out.write(b"\x00" * container_pad)

        # Big streams
        for node in big_nodes:
            data = node.reader()
            if len(data) != node.size:
                raise IOError(
                    f"stream {node.name!r} size mismatch: {len(data)} != {node.size}"
                )
            out.write(data)
            pad = (-len(data)) % _SECTOR_SIZE
            if pad:
                out.write(b"\x00" * pad)

        # Directory sectors
        for node in all_nodes:
            out.write(_pack_dir_entry(node))
        empty_dir_slots = num_dir_sectors * 4 - len(all_nodes)
        for _ in range(empty_dir_slots):
            out.write(_pack_dir_entry(None))

        # MiniFAT sectors
        if num_minifat > 0:
            padded_minifat = minifat + [_FREESECT] * (num_minifat * 128 - len(minifat))
            out.write(struct.pack(f"<{len(padded_minifat)}I", *padded_minifat))

        # FAT sectors
        out.write(struct.pack(f"<{len(fat)}I", *fat))

        # DIFAT sectors
        extra_fat = fat_sector_ids[109:]
        for idx in range(num_difat):
            chunk = extra_fat[idx * 127 : (idx + 1) * 127]
            chunk = chunk + [_FREESECT] * (127 - len(chunk))
            nxt = (
                difat_sector_ids[idx + 1]
                if idx + 1 < num_difat
                else _ENDOFCHAIN
            )
            out.write(struct.pack("<127II", *chunk, nxt))


def write_patched(
    src, dst, gamedata=None, new_items=(), script=None, streams=None, drop=()
):
    """Cross-platform drop-in replacement for ``vpxfile.write_patched``."""
    # pyrefly: ignore[missing-import]
    import vpxfile

    table = vpxfile.VpxTable(src)
    gd = table.gamedata if gamedata is None else gamedata
    if script is not None:
        gd = vpxfile.with_script(gd, script)
    n0 = table.item_count()
    if new_items:
        gd = vpxfile.with_item_count(gd, n0 + len(new_items))
    mac = table.digest(gd)
    table.ole.close()

    # Build the replacement/addition map under GameStg/
    overrides: dict[tuple[str, ...], bytes] = {
        ("GameStg", "GameData"): gd,
        ("GameStg", "MAC"): mac,
    }
    for i, item in enumerate(new_items):
        overrides[("GameStg", f"GameItem{n0 + i}")] = item
    for name, data in (streams or {}).items():
        overrides[("GameStg", name)] = data

    drop_set = {("GameStg", name) for name in (drop or ())}

    with olefile.OleFileIO(src) as ole:
        storages = [tuple(p) for p in ole.listdir(streams=False, storages=True)]
        if ("GameStg",) not in storages:
            storages.append(("GameStg",))

        stream_specs = []
        seen: set[tuple[str, ...]] = set()
        for entry in ole.listdir(streams=True, storages=False):
            key = tuple(entry)
            if key in drop_set:
                continue
            seen.add(key)
            if key in overrides:
                payload = overrides[key]
                stream_specs.append((key, len(payload), lambda b=payload: b))
            else:
                sz = ole.get_size(entry)
                stream_specs.append(
                    (key, sz, lambda e=entry, o=ole: o.openstream(e).read())
                )

        for key, payload in sorted(overrides.items()):
            if key not in seen and key not in drop_set:
                stream_specs.append((key, len(payload), lambda b=payload: b))

        write_cfb(dst, storages, stream_specs)

    return mac
