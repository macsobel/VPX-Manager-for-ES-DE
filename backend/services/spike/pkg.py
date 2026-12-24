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

import hashlib
import io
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
OPENPGP_PASSPHRASE_FORMAT = (
    "The passphrase is typed as it is: every letter, digit and sign counts, "
    "and capitals too."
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


class WrongKeyError(PkgError):
    """Raised when a key or passphrase does not open an encrypted package."""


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


# ── OpenPGP passphrase-encrypted files (RFC 4880) ──────────────────────────
# Ported from VPMU's rombuild/package.cpp (BSD-3-Clause): reads OpenPGP
# passphrase-only messages (SKESK tag 3 v4, AES-256, S2K 0/1/3 with SHA-256
# or SHA-1, SEIPD tag 18 v1, AES-256 OpenPGP CFB, Literal Data tag 11).

_PGP_SKESK = 3
_PGP_COMPRESSED = 8
_PGP_SED = 9
_PGP_MARKER = 10
_PGP_LITERAL = 11
_PGP_SEIPD = 18

_PGP_AES256 = 9
_PGP_SHA1 = 2
_PGP_SHA256 = 8


def _pgp_new_length(first: int, next_byte) -> tuple[int, bool]:
    if first < 192:
        return first, False
    if first < 224:
        return ((first - 192) << 8) + next_byte() + 192, False
    if first == 255:
        v = 0
        for _ in range(4):
            v = (v << 8) | next_byte()
        return v, False
    return 1 << (first & 0x1F), True


def _pgp_header(next_byte) -> tuple[int, int, bool, bool]:
    """Return (tag, length, partial, indeterminate)."""
    b = next_byte()
    if not (b & 0x80):
        return -1, 0, False, False
    if b & 0x40:
        tag = b & 0x3F
        length, partial = _pgp_new_length(next_byte(), next_byte)
        return tag, length, partial, False
    tag = (b >> 2) & 0x0F
    kind = b & 3
    if kind == 3:
        return tag, 0, False, True
    length = 0
    for _ in range(1 << kind):
        length = (length << 8) | next_byte()
    return tag, length, False, False


def _pgp_parse_skesk(f, file: str) -> tuple[int, int, bytes, int, int]:
    """Parse SKESK header; return (s2k, hash_alg, salt, count, data_at)."""
    f.seek(0, os.SEEK_END)
    length = f.tell()
    at = 0

    def _next() -> int:
        nonlocal at
        if at >= length:
            raise PkgError(f"{file} ends early. Is the file complete?")
        b = f.read(1)
        if len(b) != 1:
            raise PkgError(f"{file} ends early. Is the file complete?")
        at += 1
        return b[0]

    other = f"{file} is not a file VPMU can open: "
    while True:
        f.seek(at)
        tag, pkt_len, partial, indeterminate = _pgp_header(_next)
        if tag != _PGP_MARKER:
            break
        at += pkt_len

    if tag != _PGP_SKESK or partial or indeterminate or pkt_len < 4 or pkt_len > 64:
        raise PkgError(other + "it is not encrypted with a passphrase alone (OpenPGP).")
    body = bytes(_next() for _ in range(pkt_len))
    if body[0] != 4 or body[1] != _PGP_AES256:
        raise PkgError(other + "its cipher is not AES-256.")
    s2k = body[2]
    hash_alg = body[3]
    s2k_sizes = {0: 2, 1: 10, 3: 11}
    s2k_size = s2k_sizes.get(s2k, 0)
    if not s2k_size or hash_alg not in (_PGP_SHA256, _PGP_SHA1):
        raise PkgError(
            other + "its key is not made of the passphrase with SHA-256 or SHA-1."
        )
    if pkt_len != 2 + s2k_size:
        raise PkgError(
            other + "its key is a session key of its own, not the passphrase's."
        )
    salt = body[4:12] if s2k >= 1 else b""
    count = body[12] if s2k == 3 else 0
    return s2k, hash_alg, salt, count, at


def _pgp_derive_key(
    s2k: int, hash_alg: int, salt: bytes, count_byte: int, passphrase: str
) -> bytes:
    data = (salt if s2k >= 1 else b"") + passphrase.encode("utf-8")
    target = len(data)
    if s2k == 3:
        target = max(target, (16 + (count_byte & 15)) << ((count_byte >> 4) + 6))
    if target == 0:
        hashed = b""
    else:
        reps = (target + len(data) - 1) // len(data)
        hashed = (data * reps)[:target]

    if hash_alg == _PGP_SHA1:
        out = bytearray()
        zeros = 0
        while len(out) < 32:
            h = hashlib.sha1()
            if zeros:
                h.update(b"\x00" * zeros)
            h.update(hashed)
            out.extend(h.digest())
            zeros += 1
        return bytes(out[:32])
    return hashlib.sha256(hashed).digest()


def _pgp_data_problem(tag: int, version: int) -> str:
    if tag == _PGP_SED:
        return "its data has no integrity check (an old OpenPGP kind)."
    if tag != _PGP_SEIPD:
        return "no encrypted data follows its passphrase's packet."
    if version != 1:
        return "its encrypted data is of a later kind."
    return ""


def openpgp_is_passphrase_file(path) -> bool:
    """Return True when the file starts with an OpenPGP v4 SKESK packet."""
    try:
        with open(os.fspath(path), "rb") as f:
            h = f.read(3)
        if len(h) != 3:
            return False
        return (h[0] == 0x8C and h[2] == 4) or (
            h[0] == 0xC3 and h[1] < 192 and h[2] == 4
        )
    except OSError:
        return False


def openpgp_unreadable(path) -> str:
    """Return an error reason if *path* cannot be opened as an OpenPGP
    AES-256 SEIPD passphrase message, or '' when it can."""
    fs_path = os.fspath(path)
    file = os.path.basename(fs_path)
    try:
        with open(fs_path, "rb") as f:
            _s2k, _hash_alg, _salt, _count, data_at = _pgp_parse_skesk(f, file)
            f.seek(0, os.SEEK_END)
            length = f.tell()
            at = data_at
            f.seek(at)

            def _next() -> int:
                nonlocal at
                if at >= length:
                    raise PkgError(f"{file} ends early. Is the file complete?")
                b = f.read(1)
                if len(b) != 1:
                    raise PkgError(f"{file} ends early. Is the file complete?")
                at += 1
                return b[0]

            tag, _pkt_len, _partial, _indet = _pgp_header(_next)
            version = _next() if tag == _PGP_SEIPD else -1
            why = _pgp_data_problem(tag, version)
            if why:
                return f"{file} is not a file VPMU can open: {why}"
            return ""
    except (PkgError, OSError) as exc:
        return str(exc)


class _OpenPgpStream(io.RawIOBase):
    """Streaming reader over the literal data inside an OpenPGP SEIPD file."""

    def __init__(self, path: str, passphrase: str):
        self._file = os.path.basename(path)
        self._f = open(path, "rb")
        try:
            s2k, hash_alg, salt, count_byte, data_at = _pgp_parse_skesk(
                self._f, self._file
            )
            key = _pgp_derive_key(s2k, hash_alg, salt, count_byte, passphrase)
            self._aes = AES.new(key, AES.MODE_ECB)
            self._f.seek(0, os.SEEK_END)
            total_len = self._f.tell()
            self._f.seek(data_at)
            self._left = total_len - data_at

            tag, pkt_len, partial, indet = _pgp_header(self._file_byte)
            self._body = self._left if indet else pkt_len
            self._body_partial = partial
            version = self._body_byte() if tag == _PGP_SEIPD else -1
            why = _pgp_data_problem(tag, version)
            if why:
                raise PkgError(f"{self._file} is not a file VPMU can open: {why}")

            self._prev = bytearray(16)
            self._ks = bytearray(self._aes.encrypt(bytes(self._prev)))
            self._at = 0

            prefix = bytes(self._plain_byte() for _ in range(18))
            if prefix[14] != prefix[16] or prefix[15] != prefix[17]:
                raise WrongKeyError(
                    f"That passphrase does not open {self._file}. "
                    "Check it and type it again."
                )

            lit_tag, lit_len, lit_partial, lit_indet = _pgp_header(self._plain_byte)
            if lit_tag == _PGP_COMPRESSED:
                raise PkgError(
                    f"{self._file} is not a file VPMU can open: "
                    "the file in it is compressed."
                )
            if lit_tag != _PGP_LITERAL:
                raise PkgError(
                    f"{self._file} is not a file VPMU can open: it holds no file."
                )
            self._lit = (1 << 62) if lit_indet else lit_len
            self._lit_partial = lit_partial

            # Skip literal packet header: format (1), name_len (1), name, date (4)
            self._lit_byte()
            name_len = self._lit_byte()
            for _ in range(name_len + 4):
                self._lit_byte()
        except Exception:
            self._f.close()
            raise

    def readable(self) -> bool:
        return True

    def _file_byte(self) -> int:
        if self._left <= 0:
            raise PkgError(f"{self._file} ends early. Is the file complete?")
        b = self._f.read(1)
        if len(b) != 1:
            raise PkgError(f"{self._file} ends early. Is the file complete?")
        self._left -= 1
        return b[0]

    def _next_body_part(self) -> bool:
        if not self._body_partial:
            return False
        self._body, self._body_partial = _pgp_new_length(
            self._file_byte(), self._file_byte
        )
        return True

    def _body_byte(self) -> int:
        while self._body == 0:
            if not self._next_body_part():
                raise PkgError(f"{self._file} ends early. Is the file complete?")
        self._body -= 1
        return self._file_byte()

    def _plain(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            while self._body == 0:
                if not self._next_body_part():
                    return bytes(out)
            k = min(n - len(out), self._body, self._left)
            if k <= 0:
                raise PkgError(f"{self._file} ends early. Is the file complete?")
            raw = self._f.read(k)
            if not raw:
                raise PkgError(f"{self._file} ends early. Is the file complete?")
            self._body -= len(raw)
            self._left -= len(raw)
            buf = bytearray(raw)
            prev = self._prev
            ks = self._ks
            at = self._at
            aes_enc = self._aes.encrypt
            for i in range(len(buf)):
                if at == 16:
                    ks = bytearray(aes_enc(bytes(prev)))
                    at = 0
                c = buf[i]
                buf[i] = c ^ ks[at]
                prev[at] = c
                at += 1
            self._ks = ks
            self._at = at
            out.extend(buf)
        return bytes(out)

    def _plain_byte(self) -> int:
        b = self._plain(1)
        if len(b) != 1:
            raise PkgError(f"{self._file} ends early. Is the file complete?")
        return b[0]

    def _next_lit_part(self) -> bool:
        if not self._lit_partial:
            return False
        self._lit, self._lit_partial = _pgp_new_length(
            self._plain_byte(), self._plain_byte
        )
        return True

    def _lit_byte(self) -> int:
        while self._lit == 0:
            if not self._next_lit_part():
                raise PkgError(f"{self._file} ends early. Is the file complete?")
        self._lit -= 1
        return self._plain_byte()

    def read(self, size: int = -1) -> bytes:
        if self.closed:
            raise ValueError("I/O operation on closed file.")
        if size == 0:
            return b""
        chunks = []
        remaining = size if (size is not None and size > 0) else None
        while remaining is None or remaining > 0:
            if self._lit == 0 and not self._next_lit_part():
                break
            want = self._lit if remaining is None else min(remaining, self._lit)
            want = min(want, _CHUNK_SIZE)
            data = self._plain(want)
            if not data:
                break
            self._lit -= len(data)
            chunks.append(data)
            if remaining is not None:
                remaining -= len(data)
        return b"".join(chunks)

    def readinto(self, b) -> int:
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n

    def close(self) -> None:
        if not self.closed:
            try:
                self._f.close()
            finally:
                super().close()


def open_openpgp(path, passphrase: str) -> io.BufferedReader:
    """Open an OpenPGP passphrase-encrypted file as a buffered binary stream."""
    raw = _OpenPgpStream(os.fspath(path), passphrase)
    return io.BufferedReader(raw, buffer_size=_CHUNK_SIZE)
