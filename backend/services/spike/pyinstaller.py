"""PyInstaller Python 2.7 archive extractor for Dutch Pinball P-ROC sets.

Ported from VPMU's rombuild/pyinstaller.cpp (BSD-3-Clause): reads the
CArchive cookie and TOC at the end of a frozen Linux PyInstaller 2.x
program, extracts top-level scripts (omitting PyInstaller's own pyi*
bootstrap scripts) as ``<name>.py``, and extracts compiled Python 2.7
modules from its PYZ archive (filtered by top-level package names) as
``<path>.pyc`` or ``<path>/__init__.pyc``.
"""

from __future__ import annotations

import struct
import zlib

_COOKIE = b"MEI\x0c\x0b\x0a\x0b\x0e"
_COOKIE_OLD = 24
_COOKIE_NEW = 88
_PYC27_HEADER = b"\x03\xf3\x0d\x0a\x00\x00\x00\x00"


class PyInstallerError(Exception):
    """Raised when a PyInstaller archive cannot be parsed or extracted."""


class _MarshalReader:
    """Minimal safe reader for Python 2.7 marshal values in a PYZ TOC.

    Supports None, True, False, int32/int64, strings (including interned
    strings and references), tuples, lists, and dicts. Never executes
    code or constructs arbitrary Python objects.
    """

    def __init__(self, data: bytes, what: str):
        self._data = data
        self._n = len(data)
        self._at = 0
        self._what = what
        self._interned: list[str] = []

    def _bad(self) -> None:
        raise PyInstallerError(
            f"{self._what}: the table of its Python's modules can not be read."
        )

    def _need(self, count: int) -> None:
        if self._at + count > self._n:
            self._bad()

    def _byte(self) -> int:
        self._need(1)
        b = self._data[self._at]
        self._at += 1
        return b

    def _u32(self) -> int:
        self._need(4)
        (v,) = struct.unpack_from("<I", self._data, self._at)
        self._at += 4
        return v

    def read(self, depth: int = 0):
        if depth > 16:
            self._bad()
        tag = chr(self._byte())
        if tag == "N":
            return None
        if tag == "T":
            return True
        if tag == "F":
            return False
        if tag == "i":
            self._need(4)
            (v,) = struct.unpack_from("<i", self._data, self._at)
            self._at += 4
            return v
        if tag == "I":
            self._need(8)
            (v,) = struct.unpack_from("<q", self._data, self._at)
            self._at += 8
            return v
        if tag in ("s", "t", "u"):
            length = self._u32()
            self._need(length)
            raw = self._data[self._at:self._at + length]
            self._at += length
            text = raw.decode("latin-1")
            if tag == "t":
                self._interned.append(text)
            return text
        if tag == "R":
            idx = self._u32()
            if idx >= len(self._interned):
                self._bad()
            return self._interned[idx]
        if tag in ("(", "["):
            count = self._u32()
            if count > self._n:
                self._bad()
            return tuple(self.read(depth + 1) for _ in range(count))
        if tag == "{":
            items = {}
            while True:
                self._need(1)
                if self._data[self._at] == ord("0"):
                    self._at += 1
                    return items
                k = self.read(depth + 1)
                v = self.read(depth + 1)
                items[k] = v
        self._bad()


def _inflate(data: bytes, what: str) -> bytes:
    try:
        return zlib.decompress(data)
    except zlib.error as exc:
        raise PyInstallerError(
            f"{what}: a packed part of its Python does not unpack ({exc})."
        ) from exc


def extract_python(
    program: bytes,
    tops: set[str] | frozenset[str] | None = None,
    what: str = "program",
) -> list[tuple[str, bytes]]:
    """Extract Python 2.7 scripts and filtered PYZ modules from *program*.

    Returns ``[(relative_path, file_bytes), ...]``.
    Raises :class:`PyInstallerError` on any malformed archive.
    """
    def _bad(why: str) -> PyInstallerError:
        return PyInstallerError(
            f"{what} is not a PyInstaller program VPMU reads: {why}."
        )

    at = program.rfind(_COOKIE)
    if at < 0 or len(program) - at < _COOKIE_OLD:
        raise _bad("no PyInstaller archive at its end")

    cookie = _COOKIE_NEW if len(program) - at >= _COOKIE_NEW else _COOKIE_OLD
    length, toc, toc_length, pyver = struct.unpack_from(">IIII", program, at + 8)
    if pyver != 27:
        raise _bad(f"its Python is version {pyver}, not 2.7")
    if length > at + cookie or toc + toc_length > length:
        raise _bad("its archive's lengths do not agree")

    start = at + cookie - length
    top_set = set(tops) if tops else set()
    files: list[tuple[str, bytes]] = []
    seen: set[str] = set()

    def _add(path: str, data: bytes) -> None:
        if path in seen:
            raise PyInstallerError(f"{what} holds {path} twice.")
        seen.add(path)
        files.append((path, data))

    p = start + toc
    end = start + toc + toc_length
    while p < end:
        if p + 18 > end:
            raise _bad("its archive's table is cut short")
        entry, pos, packed, _size, compressed, type_byte = struct.unpack_from(
            ">IIIIBB", program, p
        )
        type_ch = chr(type_byte)
        if entry < 18 or p + entry > end or pos + packed > length:
            raise _bad("its archive's table is damaged")
        raw_name = program[p + 18:p + entry]
        nul = raw_name.find(b"\x00")
        if nul >= 0:
            raw_name = raw_name[:nul]
        name = raw_name.decode("latin-1")
        p += entry

        if type_ch not in ("s", "z"):
            continue

        raw = program[start + pos:start + pos + packed]
        data = _inflate(raw, what) if compressed else raw

        if type_ch == "s":
            if name.startswith("pyi"):
                continue
            data = data.rstrip(b"\x00")
            _add(f"{name}.py", data)
            continue

        # PYZ archive
        if len(data) < 12 or data[:4] != b"PYZ\x00":
            raise _bad(f"its module archive {name} is not a PYZ archive")
        if data[4:8] != _PYC27_HEADER[:4]:
            raise _bad("its modules are not compiled for Python 2.7")
        (table_off,) = struct.unpack_from(">I", data, 8)
        if table_off >= len(data):
            raise _bad("its module archive's table lies outside it")

        table = _MarshalReader(data[table_off:], what).read()
        if isinstance(table, dict):
            mod_entries = list(table.items())
        elif isinstance(table, tuple):
            mod_entries = [
                (e[0], e[1])
                for e in table
                if isinstance(e, tuple) and len(e) == 2
            ]
        else:
            raise _bad("its module archive's table is not as PyInstaller writes it")

        for mod_name, val in mod_entries:
            if (
                not isinstance(mod_name, str)
                or not isinstance(val, tuple)
                or len(val) != 3
                or not all(isinstance(x, int) for x in val)
            ):
                raise _bad("its module archive's table is not as PyInstaller writes it")
            if top_set and mod_name.split(".", 1)[0] not in top_set:
                continue
            is_pkg, place, packed_len = val
            if place < 0 or packed_len < 0 or place + packed_len > len(data):
                raise _bad(f"its module {mod_name} lies outside its archive")
            code = _inflate(data[place:place + packed_len], what)
            pyc = _PYC27_HEADER + code
            rel = mod_name.replace(".", "/")
            _add(f"{rel}/__init__.pyc" if is_pkg else f"{rel}.pyc", pyc)

    if not files:
        raise _bad("it holds no Python")
    return files
