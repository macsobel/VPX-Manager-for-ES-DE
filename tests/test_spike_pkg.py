"""Tests for backend.services.spike.pkg (.pkg encrypted zip reader).

All fixtures are synthetic: small zip archives built in memory with
zipfile and encrypted with Crypto.Cipher.AES into the .pkg layout.
"""

import io
import struct
import zipfile
import zlib
from pathlib import Path

import pytest
from Crypto.Cipher import AES

from backend.services.spike import pkg

TEST_KEY_STR = "SpookyAmericanPinballTestKey1234"
assert len(TEST_KEY_STR) == 32
TEST_KEY_HEX = TEST_KEY_STR.encode("latin-1").hex()
TEST_IV = bytes(range(0x10, 0x20))

STORED_PAYLOAD = b"stored rom data block " * 40
DEFLATED_PAYLOAD = (b"deflated game asset payload with repetition\n" * 60)
SUBFOLDER_PAYLOAD = b"subfolder binary content\x00\x01\x02\x03" * 20
BACKSLASH_PAYLOAD = b"windows path member bytes" * 15


def _crc(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _build_fixture_zip() -> bytes:
    """Build a small zip with stored, deflated, subfolder, and backslash entries."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("stored.bin", STORED_PAYLOAD, compress_type=zipfile.ZIP_STORED)
        zf.writestr("deflated.bin", DEFLATED_PAYLOAD, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr(
            "roms/sub/file.dat", SUBFOLDER_PAYLOAD, compress_type=zipfile.ZIP_DEFLATED
        )
        zf.writestr(
            "dir\\win_file.bin", BACKSLASH_PAYLOAD, compress_type=zipfile.ZIP_STORED
        )
    return buf.getvalue()


def _encrypt_pkg(zip_bytes: bytes, key_bytes: bytes, iv: bytes = TEST_IV) -> bytes:
    """Wrap raw zip bytes in the .pkg header and AES-256-CBC ciphertext."""
    pad_len = (-len(zip_bytes)) % 16
    padded = zip_bytes + (b" " * pad_len)
    ciphertext = AES.new(key_bytes, AES.MODE_CBC, iv=iv).encrypt(padded)
    return struct.pack("<Q", len(zip_bytes)) + iv + ciphertext


@pytest.fixture
def sample_pkg(tmp_path: Path) -> tuple[Path, bytes]:
    zip_bytes = _build_fixture_zip()
    pkg_bytes = _encrypt_pkg(zip_bytes, pkg.pkg_key(TEST_KEY_STR))
    pkg_path = tmp_path / "update.pkg"
    pkg_path.write_bytes(pkg_bytes)
    return pkg_path, zip_bytes


def test_pkg_zip_length_valid_plain_and_truncated(
    tmp_path: Path, sample_pkg: tuple[Path, bytes]
):
    pkg_path, zip_bytes = sample_pkg
    assert pkg.pkg_zip_length(pkg_path) == len(zip_bytes)

    plain_zip = tmp_path / "plain.zip"
    plain_zip.write_bytes(zip_bytes)
    assert pkg.pkg_zip_length(plain_zip) is None

    truncated = tmp_path / "truncated.pkg"
    truncated.write_bytes(pkg_path.read_bytes()[:-5])
    assert pkg.pkg_zip_length(truncated) is None

    too_short = tmp_path / "tiny.pkg"
    too_short.write_bytes(b"short")
    assert pkg.pkg_zip_length(too_short) is None

    assert pkg.pkg_zip_length(tmp_path / "does_not_exist.pkg") is None


def test_pkg_key_valid_and_invalid():
    raw = pkg.pkg_key(TEST_KEY_STR)
    assert len(raw) == 32
    assert raw == TEST_KEY_STR.encode("latin-1")
    assert pkg.pkg_key(TEST_KEY_HEX) == raw
    assert pkg.pkg_key(TEST_KEY_HEX.upper()) == raw

    with pytest.raises(pkg.PkgError) as exc_info:
        pkg.pkg_key("too-short")
    assert str(exc_info.value) == (
        "What was typed is 9 characters long. "
        "The key is 32 characters, or the same key as 64 hex digits (0-9, a-f)."
    )

    non_hex_64 = "z" * 64
    with pytest.raises(pkg.PkgError) as exc_info:
        pkg.pkg_key(non_hex_64)
    assert str(exc_info.value) == (
        "What was typed is 64 characters long. "
        "The key is 32 characters, or the same key as 64 hex digits (0-9, a-f)."
    )


def test_pkg_key_vpmu_parity_variants():
    raw_key = "VPMU made-up key, for tests only"
    assert len(raw_key) == 32
    expected = raw_key.encode("latin-1")
    hex_key = expected.hex()
    spaced = " ".join(hex_key[i:i + 2] for i in range(0, len(hex_key), 2))
    prefixed = ", ".join(
        f"0x{hex_key[i:i + 2].upper()}" for i in range(0, len(hex_key), 2)
    )

    variants = [
        raw_key,
        raw_key + "\r\n",
        " " + raw_key + "  ",
        "\t" + raw_key + " \r\n",
        "\ufeff" + raw_key,
        "\u00a0" + raw_key + "\u200b",
        '"' + raw_key + '"',
        " '" + raw_key + "' ",
        hex_key,
        " " + hex_key + "\n",
        spaced,
        prefixed,
    ]
    for variant in variants:
        assert pkg.pkg_key(variant) == expected

    leading_space_raw = " " + raw_key[:-1]
    assert len(leading_space_raw) == 32
    leading_space_bytes = pkg.pkg_key(leading_space_raw)
    assert leading_space_bytes == leading_space_raw.encode("latin-1")
    assert leading_space_bytes[0] == 0x20

    for bad in (hex_key[:63], hex_key[:62] + "g", hex_key[:63] + "g", ""):
        with pytest.raises(pkg.PkgError):
            pkg.pkg_key(bad)

    with pytest.raises(pkg.PkgError) as exc_info:
        pkg.pkg_key("x")
    assert "1 character long" in str(exc_info.value)


def test_pkg_key_variants_open_fixture_package(sample_pkg: tuple[Path, bytes]):
    pkg_path, _ = sample_pkg
    with pkg.PkgReader(pkg_path, pkg.pkg_key(TEST_KEY_STR)) as reader:
        expected_names = [m.name for m in reader.list_members()]

    spaced_hex = " ".join(
        TEST_KEY_HEX[i:i + 2] for i in range(0, len(TEST_KEY_HEX), 2)
    )
    prefixed_hex = ", ".join(
        f"0x{TEST_KEY_HEX[i:i + 2].upper()}" for i in range(0, len(TEST_KEY_HEX), 2)
    )
    variants = [
        spaced_hex,
        prefixed_hex,
        '"' + TEST_KEY_STR + '"',
        "\ufeff" + TEST_KEY_HEX,
    ]
    for variant in variants:
        with pkg.PkgReader(pkg_path, pkg.pkg_key(variant)) as reader:
            assert [m.name for m in reader.list_members()] == expected_names


def test_video_key_digits_parity():
    raw_key = "VPMU made-up key, for tests only"
    hex_key = raw_key.encode("latin-1").hex()
    digits = hex_key[:32]
    spaced_16 = " ".join(digits[i:i + 2] for i in range(0, 32, 2)) + "\r\n"
    prefixed_16 = ", ".join(f"0x{digits[i:i + 2]}" for i in range(0, 32, 2))

    assert pkg.video_key_digits(digits) == digits
    assert pkg.video_key_digits(spaced_16) == digits
    assert pkg.video_key_digits(prefixed_16) == digits
    assert pkg.video_key_digits('"' + digits + '"') == digits
    assert pkg.video_key_digits(digits.upper()) == digits.upper()

    assert pkg.video_key_digits(hex_key[:33]) == ""
    assert pkg.video_key_digits(raw_key) == ""
    assert pkg.video_key_digits("") == ""


def test_pkg_reader_lists_and_reads_members(sample_pkg: tuple[Path, bytes]):
    pkg_path, zip_bytes = sample_pkg
    key = pkg.pkg_key(TEST_KEY_STR)

    expected = {
        "stored.bin": (STORED_PAYLOAD, zipfile.ZIP_STORED),
        "deflated.bin": (DEFLATED_PAYLOAD, zipfile.ZIP_DEFLATED),
        "roms/sub/file.dat": (SUBFOLDER_PAYLOAD, zipfile.ZIP_DEFLATED),
        "dir\\win_file.bin": (BACKSLASH_PAYLOAD, zipfile.ZIP_STORED),
    }

    with pkg.PkgReader(pkg_path, key) as reader:
        assert reader.zip_length == len(zip_bytes)
        members = reader.list_members()
        assert [m.name for m in members] == list(expected.keys())

        for member in members:
            payload, method = expected[member.name]
            assert member.size == len(payload)
            assert member.crc == _crc(payload)
            assert member.method == method
            actual = b"".join(reader.read_member(member))
            assert actual == payload

        # Verify random-access stream seeking matches the plaintext zip.
        with reader.open_stream() as stream:
            stream.seek(17)
            assert stream.tell() == 17
            assert stream.read(37) == zip_bytes[17:54]
            stream.seek(-22, io.SEEK_END)
            assert stream.read(22) == zip_bytes[-22:]


def test_pkg_reader_wrong_key_and_non_pkg(
    tmp_path: Path, sample_pkg: tuple[Path, bytes]
):
    pkg_path, zip_bytes = sample_pkg
    wrong_key = pkg.pkg_key("WrongKeyForTestingPinballPkg1234")

    with pytest.raises(pkg.PkgError) as exc_info:
        pkg.PkgReader(pkg_path, wrong_key)
    assert str(exc_info.value) == (
        "That key does not open update.pkg. Check the key and type it again."
    )

    plain_zip = tmp_path / "not_a_pkg.zip"
    plain_zip.write_bytes(zip_bytes)
    with pytest.raises(pkg.PkgError) as exc_info:
        pkg.PkgReader(plain_zip, pkg.pkg_key(TEST_KEY_STR))
    assert str(exc_info.value) == "not_a_pkg.zip is not a game package (.pkg)."


def test_corrupted_stored_member_ciphertext_fails(
    tmp_path: Path, sample_pkg: tuple[Path, bytes]
):
    pkg_path, zip_bytes = sample_pkg
    key = pkg.pkg_key(TEST_KEY_STR)

    # Locate the stored member's plaintext data offset so we flip a byte
    # inside its ciphertext region (leaving block 0 and the last block intact).
    data_pos = zip_bytes.index(STORED_PAYLOAD)
    target_plain_offset = data_pos + 64
    assert target_plain_offset >= 16
    assert target_plain_offset < len(zip_bytes) - 32

    corrupted = bytearray(pkg_path.read_bytes())
    corrupted[24 + target_plain_offset] ^= 0xFF
    bad_path = tmp_path / "corrupted.pkg"
    bad_path.write_bytes(bytes(corrupted))

    try:
        reader = pkg.PkgReader(bad_path, key)
    except pkg.PkgError:
        return

    with reader:
        members = reader.list_members()
        stored_member = next(m for m in members if m.name == "stored.bin")
        with pytest.raises(pkg.PkgError) as exc_info:
            b"".join(reader.read_member(stored_member))
        assert str(exc_info.value) == (
            "corrupted.pkg holds stored.bin at the wrong CRC: "
            "it is not the file its directory says."
        )


def test_zip64_extra_field_and_eocd(tmp_path: Path):
    # Part 1: zipfile with ZIP64_VERSION and force_zip64=True on a member
    # (exercises the 0x0001 extra field).
    buf = io.BytesIO()
    payload = b"zip64 member payload bytes " * 50
    with zipfile.ZipFile(buf, "w") as zf:
        zinfo = zipfile.ZipInfo("big64.bin")
        zinfo.compress_type = zipfile.ZIP_DEFLATED
        zinfo.create_version = zipfile.ZIP64_VERSION
        zinfo.extract_version = zipfile.ZIP64_VERSION
        with zf.open(zinfo, "w", force_zip64=True) as fh:
            fh.write(payload)
    zip_bytes = buf.getvalue()

    pkg_path = tmp_path / "zip64_member.pkg"
    pkg_path.write_bytes(_encrypt_pkg(zip_bytes, pkg.pkg_key(TEST_KEY_STR)))

    with pkg.PkgReader(pkg_path, pkg.pkg_key(TEST_KEY_STR)) as reader:
        members = reader.list_members()
        assert len(members) == 1
        assert members[0].name == "big64.bin"
        assert members[0].size == len(payload)
        assert members[0].crc == _crc(payload)
        assert b"".join(reader.read_member(members[0])) == payload

    # Part 2: hand-crafted ZIP64 EOCD record + locator + 0x0001 extra field
    # using 0xFFFFFFFF sentinels for uncomp_size, comp_size, and local_offset.
    raw_name = b"crafted64.bin"
    raw_data = b"crafted zip64 content" * 10
    crc = _crc(raw_data)
    local_hdr = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        45,
        0,
        0,
        0,
        0,
        crc,
        len(raw_data),
        len(raw_data),
        len(raw_name),
        0,
    ) + raw_name
    local_offset = 0
    cd_offset = len(local_hdr) + len(raw_data)
    z64_extra = struct.pack(
        "<HHQQQ",
        0x0001,
        24,
        len(raw_data),
        len(raw_data),
        local_offset,
    )
    cd_entry = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02",
            45,
            45,
            0,
            0,
            0,
            0,
            crc,
            0xFFFFFFFF,
            0xFFFFFFFF,
            len(raw_name),
            len(z64_extra),
            0,
            0,
            0,
            0,
            0xFFFFFFFF,
        )
        + raw_name
        + z64_extra
    )
    cd_size = len(cd_entry)
    z64_eocd_offset = cd_offset + cd_size
    z64_eocd = struct.pack(
        "<4sQHHIIQQQQ",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        1,
        1,
        cd_size,
        cd_offset,
    )
    z64_locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_eocd_offset, 1)
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        0xFFFF,
        0xFFFF,
        0xFFFFFFFF,
        0xFFFFFFFF,
        0,
    )
    crafted_zip = local_hdr + raw_data + cd_entry + z64_eocd + z64_locator + eocd

    crafted_pkg = tmp_path / "crafted_zip64.pkg"
    crafted_pkg.write_bytes(_encrypt_pkg(crafted_zip, pkg.pkg_key(TEST_KEY_STR)))

    with pkg.PkgReader(crafted_pkg, pkg.pkg_key(TEST_KEY_STR)) as reader:
        members = reader.list_members()
        assert len(members) == 1
        assert members[0].name == "crafted64.bin"
        assert members[0].size == len(raw_data)
        assert members[0].crc == crc
        assert b"".join(reader.read_member(members[0])) == raw_data


def test_package_path_normalization_and_rejection():
    assert pkg.package_path("a\\b\\c.bin") == "a/b/c.bin"
    assert pkg.package_path("./a/b") == "a/b"
    assert pkg.package_path("././a\\b/c") == "a/b/c"
    assert pkg.package_path(".\\roms\\game.rom") == "roms/game.rom"

    assert pkg.package_path("/abs") == ""
    assert pkg.package_path("a/../b") == ""
    assert pkg.package_path("a//b") == ""
    assert pkg.package_path("C:/x") == ""
    assert pkg.package_path("") == ""
    assert pkg.package_path("a/./b") == ""
    assert pkg.package_path(".") == ""
    assert pkg.package_path("..") == ""
    assert pkg.package_path("./") == ""


def test_list_zip_rejects_encrypted_and_unsupported_method():
    zip_bytes = _build_fixture_zip()
    cd_pos = zip_bytes.index(b"PK\x01\x02")

    # Patch general purpose bit flag bit 0 (encrypted) in first CD entry.
    encrypted_zip = bytearray(zip_bytes)
    (orig_flags,) = struct.unpack_from("<H", encrypted_zip, cd_pos + 8)
    struct.pack_into("<H", encrypted_zip, cd_pos + 8, orig_flags | 0x0001)
    with pytest.raises(pkg.PkgError):
        pkg.list_zip(io.BytesIO(encrypted_zip), len(encrypted_zip), "enc.zip")

    # Patch compression method to 9 (Deflate64, unsupported) in first CD entry.
    method9_zip = bytearray(zip_bytes)
    struct.pack_into("<H", method9_zip, cd_pos + 10, 9)
    with pytest.raises(pkg.PkgError):
        pkg.list_zip(io.BytesIO(method9_zip), len(method9_zip), "m9.zip")


def test_plain_zip_helpers(tmp_path: Path):
    zip_bytes = _build_fixture_zip()
    plain_path = tmp_path / "plain.zip"
    plain_path.write_bytes(zip_bytes)

    members = pkg.list_plain_zip(plain_path)
    assert len(members) == 4
    by_name = {m.name: m for m in members}
    assert b"".join(pkg.read_plain_member(plain_path, by_name["stored.bin"])) == STORED_PAYLOAD
    assert b"".join(pkg.read_plain_member(plain_path, by_name["deflated.bin"])) == DEFLATED_PAYLOAD
