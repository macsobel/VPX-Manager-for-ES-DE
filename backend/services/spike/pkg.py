"""Streaming reader for Spooky Pinball and American Pinball .pkg packages.

A .pkg file is an AES-256-CBC encrypted zip archive preceded by a 24-byte
header:

- Bytes 0..7: little-endian uint64 giving the unpadded zip length.
- Bytes 8..23: the 16-byte AES-256-CBC initialization vector.
- Bytes 24..: ciphertext of the zip padded with ASCII space (0x20) bytes
  to a multiple of 16 bytes.

This module follows the format defined by VPMU's rombuild package reader
(src/vpmu-app/rombuild/package.cpp, BSD-3-Clause). Decryption is true
random access: any 16-byte block decrypts from the preceding ciphertext
block (or the header IV for block 0), so the zip central directory and
individual members are read without decrypting the entire package into
memory.
"""

from __future__ import annotations

import os
import struct
import zlib
from dataclasses import dataclass

from Crypto.Cipher import AES

_HEADER_SIZE = 24
_BLOCK_SIZE = 16
_CHUNK_SIZE = 65536
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_SURROUNDING_CHARS = " \t\r\n\u00a0\u200b\ufeff"

PKG_KEY_FORMAT = (
    "The key is 32 characters, or the same key as 64 hex digits (0-9, a-f)."
)
VIDEO_KEY_FORMAT = "The key is 32 hex digits (0-9, a-f)."

_SIG_LOCAL_HEADER = b"PK\x03\x04"
_SIG_CENTRAL_DIR = b"PK\x01\x02"
_SIG_EOCD = b"PK\x05\x06"
_SIG_ZIP64_EOCD = b"PK\x06\x06"
_SIG_ZIP64_LOCATOR = b"PK\x06\x07"

_EOCD_MIN_SIZE = 22
_EOCD_MAX_COMMENT = 65535
_ZIP64_LOCATOR_SIZE = 20
_ZIP64_EOCD_MIN_SIZE = 56
_CD_HEADER_SIZE = 46
_LOCAL_HEADER_SIZE = 30


class PkgError(Exception):
    """Raised when a .pkg file, key, or zip structure is invalid."""


def package_path(name: str) -> str:
    """Normalize a member name from a package: backslashes become
    slashes, leading "./" segments are stripped. Return "" when the
    name is unusable: empty, absolute (leading "/" or containing
    ":"), or holding an empty, "." or ".." path part.
    """
    if not name:
        return ""
    normalized = name.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized.startswith("/") or ":" in normalized:
        return ""
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return ""
    return normalized


def pkg_zip_length(path) -> int | None:
    """zip_length when the file at path has the .pkg shape, else None.
    None also when the file cannot be read.
    """
    try:
        fs_path = os.fspath(path)
        with open(fs_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            file_size = f.tell()
            if file_size < _HEADER_SIZE:
                return None
            f.seek(0)
            head = f.read(8)
            if len(head) < 8:
                return None
    except OSError:
        return None
    (zip_length,) = struct.unpack("<Q", head)
    padded = ((zip_length + _BLOCK_SIZE - 1) // _BLOCK_SIZE) * _BLOCK_SIZE
    if _HEADER_SIZE + padded != file_size:
        return None
    return zip_length


def _trim_surroundings(text: str) -> str:
    """Strip spaces, tabs, CR, LF, NBSP, ZWSP, and BOM from both ends."""
    return text.strip(_SURROUNDING_CHARS)


def _bare_key(text: str) -> str:
    """Trim surrounding copy/paste characters and at most one matching quote pair."""
    cleaned = _trim_surroundings(text)
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = _trim_surroundings(cleaned[1:-1])
    return cleaned


def _hex_digits(text: str) -> str:
    """Extract hex digits (case preserved), allowing spaces, commas, tabs,
    and 0x/0X prefixes on byte boundaries. Return "" on any other character.
    """
    digits: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if (
            ch == "0"
            and i + 1 < n
            and text[i + 1] in ("x", "X")
            and len(digits) % 2 == 0
        ):
            i += 2
            continue
        if ch in _HEX_DIGITS:
            digits.append(ch)
            i += 1
            continue
        if ch in (" ", ",", "\t"):
            i += 1
            continue
        return ""
    return "".join(digits)


def _pkg_key_error(length: int) -> PkgError:
    unit = "character" if length == 1 else "characters"
    return PkgError(f"What was typed is {length} {unit} long. {PKG_KEY_FORMAT}")


def _encode_raw_key(text: str) -> bytes:
    try:
        return text.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise _pkg_key_error(len(text)) from exc


def pkg_key(typed: str) -> bytes:
    """The 32 key bytes for a typed key.

    Accepts 32 latin-1 characters (taken verbatim after stripping
    trailing CR/LF, or after stripping surrounding copy/paste
    characters and one matching pair of quotes) or 64 hex digits (with
    optional spaces, commas, tabs, and 0x/0X byte prefixes). Raises
    PkgError for anything else.
    """
    trimmed_eol = typed.rstrip("\r\n")
    if len(trimmed_eol) == 32:
        return _encode_raw_key(trimmed_eol)

    cleaned = _bare_key(typed)
    if len(cleaned) == 32:
        return _encode_raw_key(cleaned)

    digits = _hex_digits(cleaned)
    if len(digits) == 64:
        return bytes.fromhex(digits)

    raise _pkg_key_error(len(cleaned))


def video_key_digits(typed: str) -> str:
    """The 32 hex digits of a typed video key (case preserved), or ""."""
    digits = _hex_digits(_bare_key(typed))
    return digits if len(digits) == 32 else ""


@dataclass(frozen=True)
class ZipMember:
    """A member entry read from a zip central directory."""

    name: str
    size: int
    crc: int
    method: int
    compressed_size: int = 0
    local_header_offset: int = 0


def _read_exact(stream, size: int, file: str, context: str) -> bytes:
    data = stream.read(size)
    if len(data) < size:
        raise PkgError(f"{file}: unexpected end of stream while reading {context}.")
    return data


def _find_eocd(stream, length: int, file: str) -> tuple[int, bytes]:
    if length < _EOCD_MIN_SIZE:
        raise PkgError(f"{file}: end of central directory not found.")
    search_size = min(length, _EOCD_MIN_SIZE + _EOCD_MAX_COMMENT)
    tail_start = length - search_size
    stream.seek(tail_start)
    tail = stream.read(search_size)
    if len(tail) < _EOCD_MIN_SIZE:
        raise PkgError(f"{file}: end of central directory not found.")

    pos = len(tail) - _EOCD_MIN_SIZE
    while pos >= 0:
        pos = tail.rfind(_SIG_EOCD, 0, pos + 4)
        if pos < 0:
            break
        if pos + _EOCD_MIN_SIZE <= len(tail):
            (comment_len,) = struct.unpack_from("<H", tail, pos + 20)
            if tail_start + pos + _EOCD_MIN_SIZE + comment_len == length:
                return tail_start + pos, tail[pos:pos + _EOCD_MIN_SIZE]
        pos -= 1

    raise PkgError(f"{file}: end of central directory not found.")


def _parse_zip64_extra(
    extra: bytes,
    uncomp_size: int,
    comp_size: int,
    local_offset: int,
    disk_start: int,
    file: str,
    name: str,
) -> tuple[int, int, int, int]:
    epos = 0
    end = len(extra)
    while epos + 4 <= end:
        header_id, data_size = struct.unpack_from("<HH", extra, epos)
        epos += 4
        if epos + data_size > end:
            break
        if header_id == 0x0001:
            field = extra[epos:epos + data_size]
            fpos = 0
            if uncomp_size == 0xFFFFFFFF:
                if fpos + 8 > len(field):
                    raise PkgError(f"{file}: truncated zip64 extra field for {name}.")
                (uncomp_size,) = struct.unpack_from("<Q", field, fpos)
                fpos += 8
            if comp_size == 0xFFFFFFFF:
                if fpos + 8 > len(field):
                    raise PkgError(f"{file}: truncated zip64 extra field for {name}.")
                (comp_size,) = struct.unpack_from("<Q", field, fpos)
                fpos += 8
            if local_offset == 0xFFFFFFFF:
                if fpos + 8 > len(field):
                    raise PkgError(f"{file}: truncated zip64 extra field for {name}.")
                (local_offset,) = struct.unpack_from("<Q", field, fpos)
                fpos += 8
            if disk_start == 0xFFFF:
                if fpos + 4 > len(field):
                    raise PkgError(f"{file}: truncated zip64 extra field for {name}.")
                (disk_start,) = struct.unpack_from("<I", field, fpos)
                fpos += 4
            return uncomp_size, comp_size, local_offset, disk_start
        epos += data_size
    raise PkgError(f"{file}: missing zip64 extra field for {name}.")


def list_zip(stream, length: int, file: str) -> list[ZipMember]:
    """The central directory of the zip that occupies the first
    ``length`` bytes of a seekable binary stream.

    ``file`` is a display name for error messages. Supports zip64
    (end-of-central-directory locator and record, and the 0x0001 extra
    field for 0xFFFFFFFF sizes/offsets). Raises PkgError when the end
    of the central directory cannot be found, an entry is encrypted
    (general purpose flag bit 0), or an entry's method is not 0 or 8.
    Directory entries (names ending in "/") are included in the result;
    the caller filters them.
    """
    eocd_off, eocd = _find_eocd(stream, length, file)
    (
        _sig,
        _disk_no,
        _cd_disk,
        _disk_entries,
        total_entries,
        cd_size,
        cd_offset,
        _comment_len,
    ) = struct.unpack("<4sHHHHIIH", eocd)

    # Check for a ZIP64 end-of-central-directory locator immediately
    # before the standard EOCD record.
    has_zip64_eocd = False
    if eocd_off >= _ZIP64_LOCATOR_SIZE:
        stream.seek(eocd_off - _ZIP64_LOCATOR_SIZE)
        locator = stream.read(_ZIP64_LOCATOR_SIZE)
        if len(locator) == _ZIP64_LOCATOR_SIZE and locator[:4] == _SIG_ZIP64_LOCATOR:
            _lsig, _z64_disk, z64_eocd_off, _total_disks = struct.unpack(
                "<4sIQI", locator
            )
            if z64_eocd_off + _ZIP64_EOCD_MIN_SIZE > length:
                raise PkgError(f"{file}: zip64 end of central directory out of range.")
            stream.seek(z64_eocd_off)
            z64_eocd = _read_exact(
                stream, _ZIP64_EOCD_MIN_SIZE, file, "zip64 end of central directory"
            )
            if z64_eocd[:4] != _SIG_ZIP64_EOCD:
                raise PkgError(f"{file}: invalid zip64 end of central directory.")
            (
                _zsig,
                record_size,
                _ver_made,
                _ver_needed,
                _zdisk,
                _zcd_disk,
                _zdisk_entries,
                total_entries,
                cd_size,
                cd_offset,
            ) = struct.unpack("<4sQHHIIQQQQ", z64_eocd)
            if record_size < 44:
                raise PkgError(f"{file}: invalid zip64 end of central directory size.")
            has_zip64_eocd = True

    if not has_zip64_eocd and (
        total_entries == 0xFFFF
        or cd_size == 0xFFFFFFFF
        or cd_offset == 0xFFFFFFFF
    ):
        raise PkgError(f"{file}: zip64 end of central directory locator not found.")

    if cd_offset + cd_size > length:
        raise PkgError(f"{file}: central directory extends past end of zip.")

    stream.seek(cd_offset)
    cd_data = _read_exact(stream, cd_size, file, "central directory")

    members: list[ZipMember] = []
    pos = 0
    for _ in range(total_entries):
        if pos + _CD_HEADER_SIZE > cd_size:
            raise PkgError(f"{file}: truncated central directory entry.")
        (
            sig,
            _ver_made,
            _ver_needed,
            flags,
            method,
            _mod_time,
            _mod_date,
            crc,
            comp_size,
            uncomp_size,
            name_len,
            extra_len,
            comment_len,
            disk_start,
            _int_attr,
            _ext_attr,
            local_offset,
        ) = struct.unpack_from("<4sHHHHHHIIIHHHHHII", cd_data, pos)
        if sig != _SIG_CENTRAL_DIR:
            raise PkgError(f"{file}: invalid central directory entry signature.")
        pos += _CD_HEADER_SIZE
        entry_end = pos + name_len + extra_len + comment_len
        if entry_end > cd_size:
            raise PkgError(f"{file}: truncated central directory metadata.")

        raw_name = cd_data[pos:pos + name_len]
        pos += name_len
        extra = cd_data[pos:pos + extra_len]
        pos += extra_len + comment_len

        encoding = "utf-8" if (flags & 0x0800) else "cp437"
        name = raw_name.decode(encoding, "replace")

        if flags & 0x0001:
            raise PkgError(f"{file}: encrypted zip entry is not supported ({name}).")
        if method not in (0, 8):
            raise PkgError(
                f"{file}: unsupported compression method {method} for {name}."
            )

        if (
            uncomp_size == 0xFFFFFFFF
            or comp_size == 0xFFFFFFFF
            or local_offset == 0xFFFFFFFF
            or disk_start == 0xFFFF
        ):
            uncomp_size, comp_size, local_offset, disk_start = _parse_zip64_extra(
                extra, uncomp_size, comp_size, local_offset, disk_start, file, name
            )

        members.append(
            ZipMember(
                name=name,
                size=uncomp_size,
                crc=crc,
                method=method,
                compressed_size=comp_size,
                local_header_offset=local_offset,
            )
        )

    return members


def read_zip_member(stream, member: ZipMember, file: str):
    """Generator yielding the member's bytes in chunks, from a seekable
    binary stream positioned anywhere.

    Locates the member's data through its local header (the local name
    and extra lengths may differ from the directory's). Inflates when
    method is 8 (raw deflate, zlib with wbits=-15). Verifies the
    running CRC-32 against member.crc at the end and raises PkgError on
    mismatch. Also raises PkgError when the stream ends early.
    """
    if member.method not in (0, 8):
        raise PkgError(
            f"{file}: unsupported compression method {member.method} for {member.name}."
        )

    stream.seek(member.local_header_offset)
    local_hdr = _read_exact(
        stream, _LOCAL_HEADER_SIZE, file, f"local header of {member.name}"
    )
    if local_hdr[:4] != _SIG_LOCAL_HEADER:
        raise PkgError(f"{file}: invalid local header for {member.name}.")

    name_len, extra_len = struct.unpack_from("<HH", local_hdr, 26)
    data_offset = member.local_header_offset + _LOCAL_HEADER_SIZE + name_len + extra_len
    stream.seek(data_offset)

    crc = 0
    total_out = 0

    if member.method == 0:
        remaining = member.size
        while remaining > 0:
            chunk = stream.read(min(_CHUNK_SIZE, remaining))
            if not chunk:
                raise PkgError(
                    f"{file}: unexpected end of stream reading {member.name}."
                )
            crc = zlib.crc32(chunk, crc)
            total_out += len(chunk)
            remaining -= len(chunk)
            yield chunk
    else:
        decompressor = zlib.decompressobj(wbits=-15)
        remaining = member.compressed_size
        while remaining > 0:
            raw = stream.read(min(_CHUNK_SIZE, remaining))
            if not raw:
                raise PkgError(
                    f"{file}: unexpected end of stream reading {member.name}."
                )
            remaining -= len(raw)
            try:
                out = decompressor.decompress(raw)
            except zlib.error as exc:
                raise PkgError(
                    f"{file}: corrupt deflate stream in {member.name}."
                ) from exc
            if out:
                crc = zlib.crc32(out, crc)
                total_out += len(out)
                yield out
        try:
            tail = decompressor.flush()
        except zlib.error as exc:
            raise PkgError(
                f"{file}: corrupt deflate stream in {member.name}."
            ) from exc
        if tail:
            crc = zlib.crc32(tail, crc)
            total_out += len(tail)
            yield tail
        if not decompressor.eof or total_out != member.size:
            raise PkgError(
                f"{file}: unexpected end of deflate stream reading {member.name}."
            )

    if (crc & 0xFFFFFFFF) != (member.crc & 0xFFFFFFFF):
        raise PkgError(
            f"{file} holds {member.name} at the wrong CRC: "
            "it is not the file its directory says."
        )


def _decrypt_blocks(fileobj, key: bytes, first_block: int, num_blocks: int) -> bytes:
    """Decrypt ``num_blocks`` contiguous 16-byte blocks starting at ``first_block``.

    Block 0 uses the header IV at file offset 8; block N > 0 uses
    ciphertext block N - 1 at file offset 8 + N * 16.
    """
    fileobj.seek(8 + first_block * _BLOCK_SIZE)
    need = (num_blocks + 1) * _BLOCK_SIZE
    raw = fileobj.read(need)
    if len(raw) < 2 * _BLOCK_SIZE:
        return b""
    full_blocks = (len(raw) // _BLOCK_SIZE) - 1
    iv = raw[:_BLOCK_SIZE]
    ct = raw[_BLOCK_SIZE:(full_blocks + 1) * _BLOCK_SIZE]
    return AES.new(key, AES.MODE_CBC, iv=iv).decrypt(ct)


class _PkgStream:
    """Seekable binary file-like view over the decrypted zip in a .pkg."""

    def __init__(self, path: str, key: bytes, zip_length: int):
        self._f = open(path, "rb")
        self._key = key
        self._length = zip_length
        self._pos = 0
        self._closed = False

    def _check_open(self) -> None:
        if self._closed:
            raise ValueError("I/O operation on closed stream.")

    def tell(self) -> int:
        self._check_open()
        return self._pos

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        self._check_open()
        if whence == os.SEEK_SET:
            new_pos = offset
        elif whence == os.SEEK_CUR:
            new_pos = self._pos + offset
        elif whence == os.SEEK_END:
            new_pos = self._length + offset
        else:
            raise ValueError(f"invalid whence: {whence}")
        if new_pos < 0:
            raise ValueError("negative seek position")
        self._pos = new_pos
        return self._pos

    def read(self, size: int = -1) -> bytes:
        self._check_open()
        if size == 0 or self._pos >= self._length:
            return b""
        if size is None or size < 0:
            to_read = self._length - self._pos
        else:
            to_read = min(size, self._length - self._pos)
        if to_read <= 0:
            return b""

        start = self._pos
        end = start + to_read
        first_block = start // _BLOCK_SIZE
        last_block = (end - 1) // _BLOCK_SIZE
        num_blocks = last_block - first_block + 1

        pt = _decrypt_blocks(self._f, self._key, first_block, num_blocks)
        head_skip = start - first_block * _BLOCK_SIZE
        result = pt[head_skip:head_skip + to_read]
        self._pos += len(result)
        return result

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._f.close()

    def __enter__(self) -> _PkgStream:
        self._check_open()
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False


class PkgReader:
    """A .pkg opened with its key: a seekable plaintext view of the zip
    inside, for list_zip / read_zip_member.
    """

    def __init__(self, path, key_bytes: bytes):
        self._path = os.fspath(path)
        self._display_name = os.path.basename(self._path)
        self._closed = False

        zip_length = pkg_zip_length(self._path)
        if zip_length is None:
            raise PkgError(f"{self._display_name} is not a game package (.pkg).")

        key = bytes(key_bytes)
        if len(key) != 32:
            raise PkgError(
                f"That key does not open {self._display_name}. "
                "Check the key and type it again."
            )

        self._key = key
        self.zip_length = zip_length
        self._validate_key()

    def _validate_key(self) -> None:
        bad_key_msg = (
            f"That key does not open {self._display_name}. "
            "Check the key and type it again."
        )
        if self.zip_length < 4:
            raise PkgError(bad_key_msg)
        try:
            with open(self._path, "rb") as f:
                first_pt = _decrypt_blocks(f, self._key, 0, 1)
                if len(first_pt) < 4 or first_pt[:4] != _SIG_LOCAL_HEADER:
                    raise PkgError(bad_key_msg)
                pad_len = (-self.zip_length) % _BLOCK_SIZE
                if pad_len > 0:
                    last_block = self.zip_length // _BLOCK_SIZE
                    last_pt = _decrypt_blocks(f, self._key, last_block, 1)
                    if (
                        len(last_pt) < _BLOCK_SIZE
                        or last_pt[_BLOCK_SIZE - pad_len:] != b" " * pad_len
                    ):
                        raise PkgError(bad_key_msg)
        except OSError as exc:
            raise PkgError(f"Cannot read {self._display_name}: {exc}") from exc

    def open_stream(self) -> _PkgStream:
        """Return a fresh seekable binary stream over the decrypted zip."""
        if self._closed:
            raise ValueError("PkgReader is closed.")
        return _PkgStream(self._path, self._key, self.zip_length)

    def list_members(self) -> list[ZipMember]:
        """List all central directory entries in the package's zip."""
        with self.open_stream() as stream:
            return list_zip(stream, self.zip_length, self._display_name)

    def read_member(self, member: ZipMember):
        """Yield a member's decompressed bytes in chunks."""
        with self.open_stream() as stream:
            yield from read_zip_member(stream, member, self._display_name)

    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> PkgReader:
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False


def list_plain_zip(path) -> list[ZipMember]:
    """list_zip over a regular zip file (used for already decrypted
    updates and for kit artifacts).
    """
    fs_path = os.fspath(path)
    name = os.path.basename(fs_path)
    try:
        f = open(fs_path, "rb")
    except OSError as exc:
        raise PkgError(f"Cannot open {name}: {exc}") from exc
    with f:
        f.seek(0, os.SEEK_END)
        length = f.tell()
        return list_zip(f, length, name)


def read_plain_member(path, member: ZipMember):
    """read_zip_member over a regular zip file, as a generator."""
    fs_path = os.fspath(path)
    name = os.path.basename(fs_path)
    try:
        f = open(fs_path, "rb")
    except OSError as exc:
        raise PkgError(f"Cannot open {name}: {exc}") from exc
    with f:
        yield from read_zip_member(f, member, name)
