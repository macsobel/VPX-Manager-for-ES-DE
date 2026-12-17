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

import struct
from pathlib import Path

from .diskimg import FoundFile

__all__ = [
    "SpkError",
    "SpkEntry",
    "SpkGroup",
    "SpkPackage",
    "is_spk",
    "find_spks_header",
]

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


def find_spks_header(fileobj, size):
    """Offset of the ``SPKS`` header in the first 16 MiB, or -1.

    The header is the 4 bytes ``SPKS`` with ``SPK0`` at +12.  Some
    packages (Whoa Nellie) carry an installer stub first, so the
    whole scan window matters — a header at offset 0 is common but
    not guaranteed.
    """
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
    """True when ``path`` is a readable file with an SPKS header."""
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
        self._f = open(self.path, "rb")
        try:
            self._f.seek(0, 2)
            self.size = self._f.tell()
            header_at = find_spks_header(self._f, self.size)
            if header_at < 0:
                raise SpkError("no SPKS header found in the first 16 MiB")
            self.groups = self._parse_groups(header_at)
            if not self.groups:
                raise SpkError("no SPK0 groups found in the package")
        except Exception:
            self._f.close()
            raise

    def close(self):
        try:
            self._f.close()
        except Exception:
            pass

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
