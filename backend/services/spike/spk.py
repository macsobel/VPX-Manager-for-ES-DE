"""Read-only access to Stern ``.spk`` game-code update packages.

A ``.spk`` package is how Stern publishes Spike game code as a
download: a ``SPKS`` container holding one or more ``SPK0`` groups.
Each group carries a ``SIDX`` index (a ``STRS`` string table plus
``FINF`` file entries: name, size, payload offset, stored size) and a
payload region the entries point into.  One group is the ``spike``
system update; another is the game itself, its entries named
``<folder>/<file>`` under the game's folder prefix.

This is a port of VPMU's ``read_spk`` parsing
(``src/vpmu-app/rombuild/engine.cpp`` in VPMUnleashed/vpmu, whose
rombuild files are licensed under the BSD 3-Clause License; see
``backend/services/spike/NOTICE.md``).  No VPMU code is copied
verbatim; this is an independent Python reimplementation of the same
parsing behaviour, verified against Stern's published packages.

Payloads are read by seeking in the package file — a package is
~1 GB and is never loaded whole.  Entries are expected to be stored
uncompressed (``stored_size == size``); a compressed entry is
reported through :attr:`SpkEntry.compressed` and the set builder
refuses it rather than guessing.
"""

import os
import re
import struct
import tempfile
import zipfile
from pathlib import Path

from .diskimg import FoundFile

__all__ = [
    "SpkError",
    "SpkEntry",
    "SpkGroup",
    "SpkPackage",
    "is_spk",
    "find_spks_header",
    "zip_spk_entry",
]

_SPLIT_SPK_RE = re.compile(r"\.spk\.\d+(?:\.\d+)*$", re.IGNORECASE)

_HEADER_SCAN_BYTES = 16 << 20  # SPKS may sit past an installer stub
_MAX_GROUPS = 64
_CHUNK = 1 << 20
# A group's SIDX index is small in every real package (a few hundred
# file entries at most). The cap keeps a crafted size field from
# forcing a giant single read; anything past it is refused, as is an
# index that runs past the end of the file.
_MAX_SIDX_BYTES = 64 << 20


class SpkError(Exception):
    """The .spk package could not be parsed."""


def _u32(buf, off):
    return struct.unpack_from("<I", buf, off)[0]


def _zip_stored_data_offset(fileobj, info):
    """Byte offset of a stored zip entry's data within the zip file."""
    fileobj.seek(info.header_offset)
    header = fileobj.read(30)
    if len(header) < 30 or header[:4] != b"PK\x03\x04":
        raise SpkError("bad zip local header")
    name_len, extra_len = struct.unpack_from("<HH", header, 26)
    return info.header_offset + 30 + name_len + extra_len


class _FileSlice:
    """Seekable read-only window over a byte range of an open file."""

    def __init__(self, fileobj, base, size):
        self._f = fileobj
        self._base = base
        self._size = size
        self._pos = 0

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        if whence == 0:
            new_pos = offset
        elif whence == 1:
            new_pos = self._pos + offset
        elif whence == 2:
            new_pos = self._size + offset
        else:
            raise ValueError(f"invalid whence: {whence}")
        if new_pos < 0:
            raise ValueError("negative seek position")
        self._pos = new_pos
        return self._pos

    def tell(self):
        return self._pos

    def read(self, n=-1):
        if self._pos >= self._size:
            return b""
        remaining = self._size - self._pos
        to_read = remaining if (n is None or n < 0) else min(n, remaining)
        self._f.seek(self._base + self._pos)
        data = self._f.read(to_read)
        self._pos += len(data)
        return data

    def close(self):
        self._f.close()


def zip_spk_entry(path):
    """Inspect a .zip for a .spk (or split .spk.002.000) entry.

    Returns ``(ZipInfo, is_split)`` for the largest matching entry,
    or ``(None, False)`` if the path is not a zip or holds no .spk
    entries.
    """
    path = Path(path)
    if path.suffix.lower() != ".zip":
        return None, False
    try:
        with zipfile.ZipFile(path) as zf:
            spk_entries = []
            split_entries = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
                if not parts or parts[0] == "__MACOSX":
                    continue
                low = parts[-1].lower()
                if low.endswith(".spk"):
                    spk_entries.append(info)
                elif _SPLIT_SPK_RE.search(low):
                    split_entries.append(info)
    except (zipfile.BadZipFile, OSError):
        return None, False
    if spk_entries:
        return max(spk_entries, key=lambda i: i.file_size), False
    if split_entries:
        return max(split_entries, key=lambda i: i.file_size), True
    return None, False


def find_spks_header(fileobj, size):
    """Offset of the ``SPKS`` header in the first 16 MiB, or -1.

    The header is the 4 bytes ``SPKS`` with ``SPK0`` at +12.  Some
    packages (Whoa Nellie) carry an installer stub first, so the
    whole scan window matters — a header at offset 0 is common but
    not guaranteed.
    """
    if getattr(fileobj, "seekable", lambda: True)():
        fileobj.seek(0)
    remaining = min(size, _HEADER_SCAN_BYTES)
    tail = b""
    base = 0
    while remaining > 0:
        chunk = fileobj.read(min(_CHUNK, remaining))
        if not chunk:
            return -1
        data = tail + chunk
        start = 0
        while True:
            at = data.find(b"SPKS", start)
            if at < 0:
                break
            if data[at + 12: at + 16] == b"SPK0":
                return base - len(tail) + at
            start = at + 1
        tail = data[-15:]
        base += len(chunk)
        remaining -= len(chunk)
    return -1


def is_spk(path):
    """True when ``path`` is a readable .spk (or .spk.zip) with an SPKS header."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        info, is_split = zip_spk_entry(path)
        if info is None or is_split:
            return False
        try:
            with zipfile.ZipFile(path) as zf:
                with zf.open(info) as stream:
                    return find_spks_header(stream, info.file_size) >= 0
        except (zipfile.BadZipFile, OSError):
            return False
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            return find_spks_header(f, size) >= 0
    except OSError:
        return False


class SpkEntry:
    """One FINF entry: a file inside a group.

    ``name`` is the full indexed path (``<folder>/<file>`` for game
    groups); ``offset`` is relative to the group's payload base.
    """

    __slots__ = ("name", "size", "stored_size", "offset")

    def __init__(self, name, size, stored_size, offset):
        self.name = name
        self.size = size
        self.stored_size = stored_size
        self.offset = offset

    @property
    def compressed(self):
        return self.stored_size != self.size

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"SpkEntry({self.name!r}, size={self.size})"


class SpkGroup:
    """One SPK0 group: a folder name, a payload base, and its entries."""

    __slots__ = ("folder", "data_offset", "entries")

    def __init__(self, folder, data_offset, entries):
        self.folder = folder
        self.data_offset = data_offset
        self.entries = entries

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"SpkGroup({self.folder!r}, files={len(self.entries)})"


class SpkPackage:
    """A parsed .spk package; holds the file open while in use.

    Use as a context manager (or call :meth:`close`).  ``groups`` is
    the list of :class:`SpkGroup` in package order.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._f = None
        self._cleanup_path = None
        try:
            if self.path.suffix.lower() == ".zip":
                info, is_split = zip_spk_entry(self.path)
                if info is None or is_split:
                    raise SpkError("no SPKS .spk package found in zip")
                if info.compress_type == zipfile.ZIP_STORED:
                    raw_f = open(self.path, "rb")
                    try:
                        data_offset = _zip_stored_data_offset(raw_f, info)
                    except Exception:
                        raw_f.close()
                        raise
                    self._f = _FileSlice(raw_f, data_offset, info.file_size)
                    self.size = info.file_size
                else:
                    tmp = tempfile.NamedTemporaryFile(
                        prefix="spike-spk-", suffix=".spk", delete=False
                    )
                    self._cleanup_path = tmp.name
                    try:
                        with zipfile.ZipFile(self.path) as zf:
                            with zf.open(info) as src:
                                while True:
                                    chunk = src.read(_CHUNK)
                                    if not chunk:
                                        break
                                    tmp.write(chunk)
                    finally:
                        tmp.close()
                    self._f = open(self._cleanup_path, "rb")
                    self.size = info.file_size
            else:
                self._f = open(self.path, "rb")
                self._f.seek(0, 2)
                self.size = self._f.tell()
            header_at = find_spks_header(self._f, self.size)
            if header_at < 0:
                raise SpkError("no SPKS header found in the first 16 MiB")
            self.groups = self._parse_groups(header_at)
            if not self.groups:
                raise SpkError("no SPK0 groups found in the package")
        except Exception:
            self.close()
            raise

    def close(self):
        if self._f is not None:
            try:
                self._f.close()
            except Exception:
                pass
            self._f = None
        if self._cleanup_path is not None:
            try:
                os.unlink(self._cleanup_path)
            except OSError:
                pass
            self._cleanup_path = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # ── Parsing ─────────────────────────────────────────────────────

    def _parse_groups(self, header_at):
        groups = []
        pos = header_at + 12
        length = self.size
        while pos + 16 <= length and len(groups) < _MAX_GROUPS:
            self._f.seek(pos)
            head = self._f.read(16)
            if len(head) < 16 or head[0:4] != b"SPK0" or head[8:12] != b"SIDX":
                break
            start = pos + 8
            next_pos = start + _u32(head, 4)
            sidx_size = _u32(head, 12)
            # The header magic matched, so a bad index from here is a
            # corrupt or truncated package, not the end of the group
            # list: refuse cleanly instead of silently stopping.
            if sidx_size < 0x38 or sidx_size > _MAX_SIDX_BYTES:
                raise SpkError(
                    "a game-code group's index has an implausible "
                    f"size ({sidx_size} bytes); the package is "
                    "corrupt or truncated.")
            if start + 8 + sidx_size > length:
                raise SpkError(
                    "a game-code group's index runs past the end of "
                    "the package; the package is truncated.")
            self._f.seek(start + 8)
            sidx = self._f.read(sidx_size)
            if len(sidx) < sidx_size:
                raise SpkError(
                    "a game-code group's index could not be read in "
                    "full; the package is truncated.")
            if sidx[0x30:0x34] != b"STRS":
                raise SpkError(
                    "a game-code group's index is malformed "
                    "(no string table); the package is corrupt.")
            folder = sidx[:16].split(b"\0")[0].decode("ascii", "replace")
            count = _u32(sidx, 0x28)
            strs_at = 0x38
            strs_size = _u32(sidx, 0x34)
            if strs_at + strs_size > len(sidx):
                raise SpkError(
                    "a game-code group's string table runs past its "
                    "index; the package is corrupt.")
            data_offset = start + 8 + sidx_size + 8
            entries = []
            fo = strs_at + strs_size
            for _ in range(count):
                if fo + 24 > len(sidx) or sidx[fo:fo + 4] != b"FINF":
                    raise SpkError(
                        "a game-code group's file index ends before "
                        "all its files are listed; the package is "
                        "corrupt or truncated.")
                p = fo + 8
                name_at = strs_at + _u32(sidx, p)
                if name_at >= len(sidx):
                    raise SpkError(
                        "a game-code file name points outside the "
                        "group's index; the package is corrupt.")
                end = sidx.find(b"\0", name_at)
                if end < 0:
                    raise SpkError(
                        "a game-code file name is not terminated in "
                        "the group's index; the package is corrupt.")
                name = sidx[name_at:end].decode("utf-8", "replace")
                entries.append(SpkEntry(
                    name=name,
                    size=_u32(sidx, p + 4),
                    offset=_u32(sidx, p + 8),
                    stored_size=_u32(sidx, p + 12),
                ))
                step = 8 + _u32(sidx, fo + 4)
                if step < 24:
                    # The walk must advance by at least one full
                    # record per entry, or a crafted length field
                    # could keep it re-reading the same record.
                    raise SpkError(
                        "a game-code file record has an implausible "
                        "length; the package is corrupt.")
                fo += step
            groups.append(SpkGroup(folder, data_offset, entries))
            if next_pos <= pos:
                break
            pos = next_pos
        return groups

    # ── Payload access ──────────────────────────────────────────────

    def found_file(self, group, entry):
        """A streaming :class:`FoundFile` for one entry's payload."""
        base = group.data_offset + entry.offset
        size = entry.size
        fileobj = self._f

        def chunks():
            fileobj.seek(base)
            remaining = size
            while remaining > 0:
                data = fileobj.read(min(_CHUNK, remaining))
                if not data:
                    return
                yield data
                remaining -= len(data)

        return FoundFile(entry.name, size, chunks)
