"""Tests for the Spike 1 .spk reader and .spk set builds.

All fixtures are SYNTHETIC: a minimal SPKS package is assembled
byte-by-byte in the layout VPMU's read_spk parses (SPK0 groups, a
SIDX index with a STRS string table and FINF entries), and a fake
Spike 1 CRC database is injected into the set builder via ``db=``.
No real ROMs or Stern packages are used.
"""

import struct
import sys
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from backend.services.spike import set_builder, spk  # noqa: E402


def _crc(data):
    return zlib.crc32(data) & 0xFFFFFFFF


# ── Synthetic .spk writer ───────────────────────────────────────────


def _spk_group(folder, entries):
    """One SPK0 group. entries: [(name, data, stored_size or None)]."""
    strs = b""
    name_offsets = []
    for name, _data, _stored in entries:
        name_offsets.append(len(strs))
        strs += name.encode() + b"\x00"
    sidx_size = 0x38 + len(strs) + 24 * len(entries)
    sidx = bytearray(sidx_size)
    raw_folder = folder.encode()
    sidx[0:len(raw_folder)] = raw_folder
    struct.pack_into("<I", sidx, 0x28, len(entries))
    sidx[0x30:0x34] = b"STRS"
    struct.pack_into("<I", sidx, 0x34, len(strs))
    sidx[0x38:0x38 + len(strs)] = strs
    payload = bytearray()
    fo = 0x38 + len(strs)
    for (name, data, stored), name_off in zip(entries, name_offsets):
        sidx[fo:fo + 4] = b"FINF"
        struct.pack_into("<I", sidx, fo + 4, 16)
        struct.pack_into(
            "<IIII", sidx, fo + 8,
            name_off, len(data), len(payload),
            len(data) if stored is None else stored)
        payload += data
        fo += 24
    span = 16 + sidx_size + len(payload)
    head = struct.pack("<4sI4sI", b"SPK0", span, b"SIDX", sidx_size)
    return head + bytes(sidx) + b"\x00" * 8 + bytes(payload)


def build_spk(path, groups, stub=b""):
    """Assemble a .spk file: optional stub, SPKS header, groups."""
    body = bytearray(stub)
    body += b"SPKS" + b"\x00" * 8
    for folder, entries in groups:
        body += _spk_group(folder, entries)
    path = Path(path)
    path.write_bytes(bytes(body))
    return path


# ── Canonical fixture ───────────────────────────────────────────────

FOLDER = "testgame_le"
GAME_BYTES = b"fake spike1 game binary\n" * 40
IMAGE_BYTES = b"SPIKE1IMAGE" * 300
SOUND_BYTES = b"sound-data" * 25

GAME_FILES = {
    "game": GAME_BYTES,
    "image.bin": IMAGE_BYTES,
    "sound.bin": SOUND_BYTES,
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
                      for name, data in GAME_FILES.items()],
        }],
    )


def _game_group(files=None, stored_overrides=None):
    files = GAME_FILES if files is None else files
    stored_overrides = stored_overrides or {}
    return (FOLDER, [
        (f"{FOLDER}/{name}", data, stored_overrides.get(name))
        for name, data in files.items()
    ])


def _system_group():
    return ("spike", [
        ("usr/local/spike/sys.bin", b"system-bytes" * 10, None),
        ("etc/spike.conf", b"cfg" * 10, None),
    ])


# ── Reader tests ────────────────────────────────────────────────────


def test_reader_parses_groups_and_streams(tmp_path):
    path = build_spk(tmp_path / "game-1_00_0.spk",
                     [_system_group(), _game_group()])
    assert spk.is_spk(path)
    with spk.SpkPackage(path) as pkg:
        assert [g.folder for g in pkg.groups] == ["spike", FOLDER]
        game_group = pkg.groups[1]
        assert len(game_group.entries) == 3
        entry = next(e for e in game_group.entries
                     if e.name == f"{FOLDER}/game")
        assert entry.size == len(GAME_BYTES)
        assert not entry.compressed
        found = pkg.found_file(game_group, entry)
        data = b"".join(found.chunks())
        assert data == GAME_BYTES
        assert _crc(data) == _crc(GAME_BYTES)


def test_reader_finds_header_past_an_installer_stub(tmp_path):
    # Whoa Nellie's package carries its SPKS header past a stub; the
    # scan window must find it well past offset 0.
    stub = b"INSTALLER-STUB" * 400  # 5600 bytes, no SPKS inside
    path = build_spk(tmp_path / "wn-1_00_0.spk",
                     [_system_group(), _game_group()], stub=stub)
    assert spk.is_spk(path)
    with spk.SpkPackage(path) as pkg:
        assert [g.folder for g in pkg.groups] == ["spike", FOLDER]


def test_reader_rejects_non_spk(tmp_path):
    path = tmp_path / "notes.spk"
    path.write_bytes(b"just some text, no package here" * 10)
    assert not spk.is_spk(path)
    with pytest.raises(spk.SpkError):
        spk.SpkPackage(path)


# ── Index bounds (mega-pass Medium) ─────────────────────────────────
# A group header whose SIDX size is implausible or runs past the end
# of the file is a corrupt/truncated package: a clean SpkError, not a
# giant read or a silently empty group list.


def _package_with_sidx_size(tmp_path, name, sidx_size, sidx_bytes=b""):
    """One SPK0 group whose header claims ``sidx_size`` index bytes."""
    head = struct.pack("<4sI4sI", b"SPK0", 16 + sidx_size, b"SIDX",
                       sidx_size)
    path = tmp_path / name
    path.write_bytes(b"SPKS" + b"\x00" * 8 + head + sidx_bytes)
    return path


def test_reader_refuses_oversized_sidx(tmp_path):
    path = _package_with_sidx_size(tmp_path, "huge.spk", 0x7FFFFFFF)
    with pytest.raises(spk.SpkError, match="implausible"):
        spk.SpkPackage(path)


def test_reader_refuses_sidx_running_past_eof(tmp_path):
    # The claimed index fits the cap but not the actual file.
    path = _package_with_sidx_size(tmp_path, "truncated.spk", 4096,
                                   sidx_bytes=b"\x00" * 64)
    with pytest.raises(spk.SpkError, match="truncated"):
        spk.SpkPackage(path)


def test_reader_refuses_truncated_finf_chain(tmp_path):
    # A valid group, except the FINF record's length field is shrunk
    # so the walk cannot advance past the first record.
    folder, entries = _game_group()
    group = bytearray(_spk_group(folder, entries))
    # First FINF sits after the 16-byte group head, the 0x38-byte
    # fixed index part and the string table.
    strs_len = sum(len(name) + 1 for name, _d, _s in entries)
    finf_at = 16 + 0x38 + strs_len
    assert group[finf_at:finf_at + 4] == b"FINF"
    struct.pack_into("<I", group, finf_at + 4, 0)  # length 0: no advance
    path = tmp_path / "stuck.spk"
    path.write_bytes(b"SPKS" + b"\x00" * 8 + bytes(group))
    with pytest.raises(spk.SpkError, match="implausible"):
        spk.SpkPackage(path)


# ── Build-from-.spk tests (through the real builder) ────────────────


def test_build_set_from_spk(tmp_path):
    path = build_spk(tmp_path / "testgame_le-1_00_0.spk",
                     [_system_group(), _game_group()])
    out_dir = tmp_path / "out"
    result = set_builder.build_set(path, out_dir, db=_fake_db())
    assert result["success"], result
    assert result["system"] == "spike1"
    assert result["set"] == "tgame_100h"
    assert result["file_count"] == 3
    with zipfile.ZipFile(out_dir / "tgame_100h.zip") as zf:
        # Exactly the set's files, flat — the system group's files
        # never land in the set.
        assert sorted(zf.namelist()) == sorted(GAME_FILES)
        db_files = {n: (s, c) for n, s, c in _fake_db().SPIKE1_SETS[0]["files"]}
        for info in zf.infolist():
            size, crc = db_files[info.filename]
            assert info.file_size == size
            assert info.CRC == crc
            assert info.compress_type == zipfile.ZIP_STORED
            # No forced ZIP64 extras (PinMAME's unzip is old).
            assert info.extra == b""


def test_build_set_from_spk_identify(tmp_path):
    path = build_spk(tmp_path / "testgame_le-1_00_0.spk",
                     [_system_group(), _game_group()])
    info = set_builder.identify_source(path, db=_fake_db())
    assert info["system"] == "spike1"
    assert info["source"] == "spk"
    assert info["matched_set"] == "tgame_100h"
    assert info["delta_update"] is False


def test_folder_matching_is_case_insensitive(tmp_path):
    # Mega-pass Low: the builder compared folder names
    # case-sensitively while spike_service compares them
    # case-insensitively (database folders are mixed-case). A
    # package whose group folder differs only in case must still
    # identify against the database folder.
    upper = FOLDER.upper()
    group = (upper, [
        (f"{upper}/{name}", data, None) for name, data in GAME_FILES.items()
    ])
    path = build_spk(tmp_path / "TESTGAME_LE-1_00_0.spk",
                     [_system_group(), group])
    info = set_builder.identify_source(path, db=_fake_db())
    assert info["system"] == "spike1"
    assert info["matched_set"] == "tgame_100h"


def test_delta_spk_gets_its_own_refusal(tmp_path):
    files = {k: v for k, v in GAME_FILES.items() if k != "image.bin"}
    path = build_spk(tmp_path / "testgame_le-1_00_1.spk",
                     [_system_group(), _game_group(files=files)])
    info = set_builder.identify_source(path, db=_fake_db())
    assert info["delta_update"] is True
    result = set_builder.build_set(path, tmp_path / "out", db=_fake_db())
    assert not result["success"]
    assert "update-only (delta)" in result["error"]
    assert "image.bin" in result["error"]


def test_compressed_entry_is_refused_cleanly(tmp_path):
    path = build_spk(
        tmp_path / "testgame_le-1_00_0.spk",
        [_system_group(),
         _game_group(stored_overrides={"game": len(GAME_BYTES) + 7})])
    result = set_builder.build_set(path, tmp_path / "out", db=_fake_db())
    assert not result["success"]
    assert "compressed" in result["error"]


def test_unknown_version_spk_explains(tmp_path):
    files = dict(GAME_FILES)
    files["game"] = b"a different build entirely" * 10
    path = build_spk(tmp_path / "testgame_le-1_01_0.spk",
                     [_system_group(), _game_group(files=files)])
    result = set_builder.build_set(path, tmp_path / "out", db=_fake_db())
    assert not result["success"]
    assert "doesn't match any Spike 1 set" in result["error"]
    assert "1.00.0" in result["error"]  # the known version is named


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_build_set_from_spk_zip(tmp_path, compression):
    raw_spk = build_spk(tmp_path / "testgame_le-1_00_0.spk",
                        [_system_group(), _game_group()])
    zip_path = tmp_path / "testgame_le-1_00_0.spk.zip"
    with zipfile.ZipFile(zip_path, "w", compression=compression) as zf:
        zf.write(raw_spk, arcname="testgame_le-1_00_0.spk")
    assert spk.is_spk(zip_path)
    info = set_builder.identify_source(zip_path, db=_fake_db())
    assert info["source"] == "spk"
    assert info["matched_set"] == "tgame_100h"
    out_dir = tmp_path / "out"
    result = set_builder.build_set(zip_path, out_dir, db=_fake_db())
    assert result["success"], result["error"]
    assert result["set"] == "tgame_100h"
    assert (out_dir / "tgame_100h.zip").is_file()
