"""Tests for backend.services.spike.family_builder (.ed and P-ROC builders).

All fixtures are synthetic and built in memory or under pytest's tmp_path.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

from Crypto.Cipher import AES

from backend.services.spike import family_builder, family_recipes, pkg

TEST_KEY_STR = "SpookyAmericanPinballTestKey1234"
assert len(TEST_KEY_STR) == 32
TEST_IV = bytes(range(0x10, 0x20))


def _crc(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_zip_bytes(members: list[tuple[str, bytes, int]]) -> bytes:
    """Build a zip archive from (name, data, compress_type) tuples."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data, method in members:
            zf.writestr(name, data, compress_type=method)
    return buf.getvalue()


def _encrypt_pkg(zip_bytes: bytes, key_bytes: bytes, iv: bytes = TEST_IV) -> bytes:
    """Wrap raw zip bytes in the .pkg header and AES-256-CBC ciphertext."""
    pad_len = (-len(zip_bytes)) % 16
    padded = zip_bytes + (b" " * pad_len)
    ciphertext = AES.new(key_bytes, AES.MODE_CBC, iv=iv).encrypt(padded)
    return struct.pack("<Q", len(zip_bytes)) + iv + ciphertext


def _build_tar_gz_bytes(members: list[tuple[str, bytes]]) -> bytes:
    """Build a gzipped tar archive from (name, data) pairs."""
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data in members:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return gzip.compress(tar_buf.getvalue())


def _build_minimal_elf64_soname(soname: str) -> bytes:
    """Build a minimal ELF64 little-endian shared object carrying DT_SONAME."""
    dynstr = b"\x00" + soname.encode("utf-8") + b"\x00"
    dynamic = (
        struct.pack("<qQ", 5, 0)    # DT_STRTAB
        + struct.pack("<qQ", 14, 1)  # DT_SONAME -> offset 1 in dynstr
        + struct.pack("<qQ", 0, 0)   # DT_NULL
    )
    str_off = 64
    dyn_off = str_off + len(dynstr)
    shoff = dyn_off + len(dynamic)

    e_ident = b"\x7fELF\x02\x01\x01" + b"\x00" * 9
    ehdr = struct.pack(
        "<16sHHIQQQIHHHHHH",
        e_ident,
        3,      # ET_DYN
        62,     # EM_X86_64
        1,      # EV_CURRENT
        0,      # e_entry
        0,      # e_phoff
        shoff,  # e_shoff
        0,      # e_flags
        64,     # e_ehsize
        0,      # e_phentsize
        0,      # e_phnum
        64,     # e_shentsize
        3,      # e_shnum
        0,      # e_shstrndx
    )
    sh_null = b"\x00" * 64
    sh_dyn = struct.pack(
        "<IIQQQQIIQQ",
        0,            # sh_name
        6,            # SHT_DYNAMIC
        0,            # sh_flags
        0,            # sh_addr
        dyn_off,      # sh_offset
        len(dynamic), # sh_size
        2,            # sh_link -> .dynstr
        0,            # sh_info
        8,            # sh_addralign
        16,           # sh_entsize
    )
    sh_str = struct.pack(
        "<IIQQQQIIQQ",
        0,           # sh_name
        3,           # SHT_STRTAB
        0,           # sh_flags
        0,           # sh_addr
        str_off,     # sh_offset
        len(dynstr), # sh_size
        0,           # sh_link
        0,           # sh_info
        1,           # sh_addralign
        0,           # sh_entsize
    )
    return ehdr + dynstr + dynamic + sh_null + sh_dyn + sh_str


def _spooky_fixture():
    """Return (db, members) for a synthetic Evil Dead style .ed set."""
    version_bytes = b"2026.10.30\n"
    player_bytes = b"\x7fELFspooky-linux-player-binary"
    extra_bytes = b"extra-asset-payload"
    members = [
        ("version.txt", version_bytes),
        ("uptest/main.x86_64", player_bytes),
        ("assets/table.dat", extra_bytes),
    ]
    db = SimpleNamespace(
        SPOOKY_SETS=[
            {
                "set": "evildead_261030",
                "title": "Evil Dead (2026.10.30)",
                "code": "2026.10.30",
                "family": "spooky",
                "input_kind": "ed",
                "key_required": False,
                "parts": [
                    {
                        "kind": "unity_player",
                        "detail": "Unity 2022.3.6f1",
                        "approx_mb": 18,
                    }
                ],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [],
                "unity": {"version": "2022.3.6f1", "changeset": "b9e6e7e9fa2d"},
                "files": [
                    ("game/code/version.txt", len(version_bytes), _crc(version_bytes)),
                    (
                        "game/code/uptest/main.x86_64",
                        len(player_bytes),
                        _crc(player_bytes),
                    ),
                ],
            }
        ],
        PROC_SETS=[],
    )
    return db, members


def _scooby_fixture():
    """Return (db, members) for a synthetic Scooby-Doo style .scooby set."""
    version_bytes = b"2024.06.01\n"
    player_bytes = b"\x7fELFscooby-linux-player-binary"
    dll_bytes = b"managed-assembly-payload"
    members = [
        ("version.txt", version_bytes),
        ("main.x86_64", player_bytes),
        ("main_Data/Managed/Assembly-CSharp.dll", dll_bytes),
    ]
    db = SimpleNamespace(
        SPOOKY_SETS=[
            {
                "set": "scooby_240601",
                "title": "Scooby-Doo (2024.06.01)",
                "code": "2024.06.01",
                "family": "spooky",
                "input_kind": "scooby",
                "folder": "uptest",
                "key_required": False,
                "parts": [
                    {
                        "kind": "unity_player",
                        "detail": "Unity 2021.3.16f1",
                        "approx_mb": 16,
                    }
                ],
                "playable": {"windows": True, "macos": False, "linux": True},
                "display_layout": [],
                "unity": {"version": "2021.3.16f1", "changeset": "4016570cf34f"},
                "files": [
                    (
                        "game/code/uptest/version.txt",
                        len(version_bytes),
                        _crc(version_bytes),
                    ),
                    (
                        "game/code/uptest/main.x86_64",
                        len(player_bytes),
                        _crc(player_bytes),
                    ),
                    (
                        "game/code/uptest/main_Data/Managed/Assembly-CSharp.dll",
                        len(dll_bytes),
                        _crc(dll_bytes),
                    ),
                ],
            }
        ],
        PROC_SETS=[],
    )
    return db, members


def _rick_and_morty_proc_fixture():
    """Return (db, members) for a synthetic Rick and Morty P-ROC set."""
    cfg_bytes = b"game_name: rickandmorty\n"
    py_bytes = b"print('wubba lubba dub dub')\n"
    asset_bytes = b"portal-sound-data" * 4
    members = [
        ("config/game_default_data.yaml", cfg_bytes, zipfile.ZIP_STORED),
        ("RAMGame.py", py_bytes, zipfile.ZIP_DEFLATED),
        ("assets/sound.bin", asset_bytes, zipfile.ZIP_DEFLATED),
    ]
    db = SimpleNamespace(
        SPOOKY_SETS=[],
        PROC_SETS=[
            {
                "set": "ram_104",
                "title": "Rick and Morty (1.04)",
                "code": "1.04",
                "package": "ram-gamecode.pkg",
                "maker": "Spooky Pinball",
                "family": "spooky",
                "input_kind": "pkg",
                "folder": "RickAndMorty",
                "key_required": True,
                "parts": [
                    {
                        "kind": "python_kit",
                        "detail": "Python 2.7 and its packages",
                        "approx_mb": 31,
                    },
                ],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [],
                "unity": None,
                "files": [
                    (
                        "game/RickAndMorty/config/game_default_data.yaml",
                        len(cfg_bytes),
                        _crc(cfg_bytes),
                    ),
                    (
                        "game/RickAndMorty/RAMGame.py",
                        len(py_bytes),
                        _crc(py_bytes),
                    ),
                ],
            }
        ],
    )
    return db, members


def _proc_fixture():
    """Return (db, members) for a synthetic ACNC style P-ROC set."""
    cfg_bytes = b"game_name: acnc\n"
    py_bytes = b"print('hello acnc')\n"
    player_bytes = b"\x7fELFacnc-linux-player"
    asset_bytes = b"sound-bank-data" * 4
    members = [
        ("config/game_default_data.yaml", cfg_bytes, zipfile.ZIP_STORED),
        ("ACGame.py", py_bytes, zipfile.ZIP_DEFLATED),
        ("uptest/main.x86_64", player_bytes, zipfile.ZIP_STORED),
        ("assets/sound.bin", asset_bytes, zipfile.ZIP_DEFLATED),
    ]
    db = SimpleNamespace(
        SPOOKY_SETS=[],
        PROC_SETS=[
            {
                "set": "acnc_1105",
                "title": "Alice Cooper's Nightmare Castle (1.1.0.5)",
                "code": "1.1.0.5",
                "package": "ac-gamecode.pkg",
                "maker": "Spooky Pinball",
                "family": "spooky",
                "input_kind": "pkg",
                "key_required": True,
                "parts": [
                    {
                        "kind": "unity_player",
                        "detail": "Unity 2019.3.0b10",
                        "approx_mb": 11,
                    },
                    {
                        "kind": "python_kit",
                        "detail": "Python 2.7 and its packages",
                        "approx_mb": 31,
                    },
                ],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [],
                "unity": {"version": "2019.3.0b10", "changeset": "7955ac590a97"},
                "files": [
                    (
                        "game/code/config/game_default_data.yaml",
                        len(cfg_bytes),
                        _crc(cfg_bytes),
                    ),
                    ("game/code/ACGame.py", len(py_bytes), _crc(py_bytes)),
                    (
                        "game/code/uptest/main.x86_64",
                        len(player_bytes),
                        _crc(player_bytes),
                    ),
                ],
            }
        ],
    )
    return db, members


def _make_fake_linux_kit():
    """Return (kit_rows, {file_name: bytes}) for a tiny synthetic Linux kit."""
    py_zip_bytes = _build_zip_bytes(
        [
            ("bin/python2.7", b"fake-python-bin", zipfile.ZIP_STORED),
            ("lib/python2.7/os.py", b"# os.py\n", zipfile.ZIP_DEFLATED),
            ("lib/python2.7/site.py", b"# site.py\n", zipfile.ZIP_DEFLATED),
            ("LICENSE.txt", b"PSF license\n", zipfile.ZIP_STORED),
        ]
    )
    wheel_bytes = _build_zip_bytes(
        [
            ("yaml/__init__.py", b"# yaml\n", zipfile.ZIP_DEFLATED),
            ("PyYAML-5.4.1.data/data/extra.txt", b"skip me", zipfile.ZIP_STORED),
        ]
    )
    sdist_bytes = _build_tar_gz_bytes(
        [
            ("pyOSC-0.3.5/OSC.py", b"# OSC module\n"),
            ("pyOSC-0.3.5/lesser.txt", b"LGPL text\n"),
            ("pyOSC-0.3.5/tests/test_osc.py", b"# test\n"),
        ]
    )
    elf_bytes = _build_minimal_elf64_soname("libSDL2-2.0.so.0")
    sdl_wheel_bytes = _build_zip_bytes(
        [
            ("sdl2dll/dll/libSDL2-2.0.so.0.2800.4", elf_bytes, zipfile.ZIP_STORED),
            (
                "pysdl2_dll-2.28.4.dist-info/LICENSE.txt",
                b"zlib license\n",
                zipfile.ZIP_STORED,
            ),
        ]
    )

    artifacts = {
        "vpmu-python-2.7.18-linux-x86_64.zip": py_zip_bytes,
        "PyYAML-5.4.1-cp27-cp27mu-manylinux1_x86_64.whl": wheel_bytes,
        "pyOSC-0.3.5b-5294.tar.gz": sdist_bytes,
        "pysdl2_dll-2.28.4-py2.py3-none-manylinux2014_x86_64.whl": sdl_wheel_bytes,
    }
    kit_rows = [
        {
            "file": "vpmu-python-2.7.18-linux-x86_64.zip",
            "maker": "VPMU",
            "url": "https://example.invalid/python.zip",
            "size": len(py_zip_bytes),
            "sha256": _sha256(py_zip_bytes),
            "kind": "python_zip",
        },
        {
            "file": "PyYAML-5.4.1-cp27-cp27mu-manylinux1_x86_64.whl",
            "maker": "PyPI",
            "url": "https://example.invalid/pyyaml.whl",
            "size": len(wheel_bytes),
            "sha256": _sha256(wheel_bytes),
            "kind": "wheel",
        },
        {
            "file": "pyOSC-0.3.5b-5294.tar.gz",
            "maker": "PyPI",
            "url": "https://example.invalid/pyosc.tar.gz",
            "size": len(sdist_bytes),
            "sha256": _sha256(sdist_bytes),
            "kind": "sdist",
            "take": "OSC.py",
            "licence": "lesser.txt",
        },
        {
            "file": "pysdl2_dll-2.28.4-py2.py3-none-manylinux2014_x86_64.whl",
            "maker": "PyPI",
            "url": "https://example.invalid/pysdl2_dll.whl",
            "size": len(sdl_wheel_bytes),
            "sha256": _sha256(sdl_wheel_bytes),
            "kind": "sdl_wheel",
        },
    ]
    return kit_rows, artifacts


def _all_string_values(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _all_string_values(v)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            yield from _all_string_values(item)


# -- Spooky .ed tests ------------------------------------------------------


def test_build_spooky_ed_success(tmp_path: Path):
    db, members = _spooky_fixture()
    ed_path = tmp_path / "2026.10.30.ed"
    ed_path.write_bytes(_build_tar_gz_bytes(members))
    out_dir = tmp_path / "out"

    res = family_builder.build_spooky_ed(
        ed_path, out_dir, db=db, platform="linux"
    )
    assert res["success"] is True
    assert res["error"] is None
    assert res["set"] == "evildead_261030"
    assert res["system"] == "spooky"
    assert res["file_count"] == len(members)
    assert res["parts_needed"] is None
    assert len(res["parts_info"]) == 1
    assert res["parts_info"][0]["kind"] == "unity_player"

    zip_path = out_dir / "evildead_261030.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.namelist() == ["game/code/" + name for name, _ in members]
        for name, data in members:
            assert zf.read("game/code/" + name) == data


def test_build_spooky_ed_corrupted_crc_fails(tmp_path: Path):
    db, members = _spooky_fixture()
    bad_members = [
        (name, (b"X" * len(data)) if name == "version.txt" else data)
        for name, data in members
    ]
    ed_path = tmp_path / "2026.10.30.ed"
    ed_path.write_bytes(_build_tar_gz_bytes(bad_members))
    out_dir = tmp_path / "out"

    res = family_builder.build_spooky_ed(
        ed_path, out_dir, db=db, platform="linux"
    )
    assert res["success"] is False
    assert "The files do not match the set." in res["error"]
    assert not (out_dir / "evildead_261030.zip").exists()


def test_build_spooky_ed_outside_folder_fails(tmp_path: Path):
    db, members = _spooky_fixture()
    bad_members = members + [("../evil", b"escape")]
    ed_path = tmp_path / "2026.10.30.ed"
    ed_path.write_bytes(_build_tar_gz_bytes(bad_members))
    out_dir = tmp_path / "out"

    res = family_builder.build_spooky_ed(
        ed_path, out_dir, db=db, platform="linux"
    )
    assert res["success"] is False
    assert "outside the package's folder" in res["error"]
    assert not (out_dir / "evildead_261030.zip").exists()


def test_build_spooky_ed_unknown_version_fails(tmp_path: Path):
    db, members = _spooky_fixture()
    wrong_size_members = [
        (name, (data + b"extra") if name == "version.txt" else data)
        for name, data in members
    ]
    ed_path = tmp_path / "2026.10.30.ed"
    ed_path.write_bytes(_build_tar_gz_bytes(wrong_size_members))
    out_dir = tmp_path / "out"

    res = family_builder.build_spooky_ed(
        ed_path, out_dir, db=db, platform="linux"
    )
    assert res["success"] is False
    assert "not those of a version PinMAME has a set for" in res["error"]
    assert "evildead_261030 (2026.10.30)" in res["error"]


def test_build_spooky_scooby_success(tmp_path: Path):
    db, members = _scooby_fixture()
    scooby_path = tmp_path / "2024.06.01.scooby"
    scooby_path.write_bytes(_build_tar_gz_bytes(members))
    out_dir = tmp_path / "out"

    res = family_builder.build_spooky_ed(
        scooby_path, out_dir, db=db, platform="linux"
    )
    assert res["success"] is True
    assert res["error"] is None
    assert res["set"] == "scooby_240601"
    assert res["system"] == "spooky"
    assert res["file_count"] == len(members)
    assert res["parts_needed"] is None

    zip_path = out_dir / "scooby_240601.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.namelist() == [
            "game/code/uptest/" + name for name, _ in members
        ]
        for name, data in members:
            assert zf.read("game/code/uptest/" + name) == data


def test_build_spooky_scooby_corrupted_crc_fails(tmp_path: Path):
    db, members = _scooby_fixture()
    bad_members = [
        (name, (b"X" * len(data)) if name == "version.txt" else data)
        for name, data in members
    ]
    scooby_path = tmp_path / "2024.06.01.scooby"
    scooby_path.write_bytes(_build_tar_gz_bytes(bad_members))
    out_dir = tmp_path / "out"

    res = family_builder.build_spooky_ed(
        scooby_path, out_dir, db=db, platform="linux"
    )
    assert res["success"] is False
    assert "The files do not match the set." in res["error"]
    assert not (out_dir / "scooby_240601.zip").exists()


def test_identify_spooky_scooby(tmp_path: Path):
    db, members = _scooby_fixture()
    scooby_path = tmp_path / "2024.06.01.scooby"
    scooby_path.write_bytes(_build_tar_gz_bytes(members))

    info = family_builder.identify_spooky_ed(scooby_path, db=db)
    assert info["matched_set"] == "scooby_240601"
    assert info["candidate_sets"] == ["scooby_240601"]
    assert info["file_count"] == len(members)


def test_build_proc_rick_and_morty_folder_placement(tmp_path: Path):
    db, members = _rick_and_morty_proc_fixture()
    pkg_path = tmp_path / "ram-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"

    res = family_builder.build_proc_package(
        pkg_path, out_dir, db=db, key=TEST_KEY_STR, platform="linux"
    )
    assert res["success"] is True, res
    assert res["set"] == "ram_104"
    assert res["system"] == "spooky"

    zip_path = out_dir / "ram_104.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.namelist() == [
            "game/RickAndMorty/" + name for name, _, _ in members
        ]
        for name, data, _ in members:
            assert zf.read("game/RickAndMorty/" + name) == data


# -- P-ROC .pkg and .zip tests --------------------------------------------


def test_build_proc_pkg_without_key_stops(tmp_path: Path):
    db, members = _proc_fixture()
    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"

    res = family_builder.build_proc_package(
        pkg_path, out_dir, db=db, key=None, platform="macos"
    )
    assert res["success"] is False
    assert "is encrypted with a key VPMU does not have" in res["error"]
    assert not out_dir.exists()


def test_build_proc_pkg_wrong_key_fails(tmp_path: Path):
    db, members = _proc_fixture()
    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"

    res = family_builder.build_proc_package(
        pkg_path,
        out_dir,
        db=db,
        key="WrongKeyForTestingPinballPkg1234",
        platform="macos",
    )
    assert res["success"] is False
    assert "That key does not open ac-gamecode.pkg" in res["error"]
    assert not out_dir.exists()


def test_build_proc_pkg_right_key_and_no_key_leak(tmp_path: Path):
    db, members = _proc_fixture()
    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"
    parts_root = tmp_path / "parts"

    res = family_builder.build_proc_package(
        pkg_path,
        out_dir,
        db=db,
        key=TEST_KEY_STR,
        parts_root=parts_root,
        platform="macos",
    )
    assert res["success"] is True
    assert res["set"] == "acnc_1105"
    assert res["system"] == "spooky"

    zip_path = out_dir / "acnc_1105.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert zf.namelist() == ["game/code/" + name for name, _, _ in members]
        for name, data, _ in members:
            assert zf.read("game/code/" + name) == data

    key_bytes = TEST_KEY_STR.encode("latin-1")
    for root_dir in (out_dir, parts_root):
        if root_dir.exists():
            for p in root_dir.rglob("*"):
                if p.is_file():
                    assert key_bytes not in p.read_bytes()

    for text in _all_string_values(res):
        assert TEST_KEY_STR not in text


def test_build_proc_pkg_corrupted_rom_member_fails(tmp_path: Path):
    db, members = _proc_fixture()
    zip_bytes = bytearray(_build_zip_bytes(members))

    # Corrupt stored member bytes while leaving central directory CRC untouched.
    target_data = members[0][1]
    pos = zip_bytes.index(target_data)
    zip_bytes[pos] ^= 0xFF

    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(bytes(zip_bytes), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"

    res = family_builder.build_proc_package(
        pkg_path, out_dir, db=db, key=TEST_KEY_STR, platform="macos"
    )
    assert res["success"] is False
    assert res["error"]
    assert not (out_dir / "acnc_1105.zip").exists()


def test_build_proc_duplicate_member_rules(tmp_path: Path):
    db, members = _proc_fixture()

    # Identical duplicate builds cleanly.
    dup_same = members + [members[0]]
    same_zip = tmp_path / "same_dup.zip"
    same_zip.write_bytes(_build_zip_bytes(dup_same))
    out_same = tmp_path / "out_same"

    res_same = family_builder.build_proc_package(
        same_zip, out_same, db=db, platform="macos"
    )
    assert res_same["success"] is True
    assert res_same["file_count"] == len(members)

    # Different duplicate fails.
    dup_diff = members + [("assets/sound.bin", b"different-bytes", zipfile.ZIP_STORED)]
    diff_zip = tmp_path / "diff_dup.zip"
    diff_zip.write_bytes(_build_zip_bytes(dup_diff))
    out_diff = tmp_path / "out_diff"

    res_diff = family_builder.build_proc_package(
        diff_zip, out_diff, db=db, platform="macos"
    )
    assert res_diff["success"] is False
    assert "twice, different each time" in res_diff["error"]
    assert not (out_diff / "acnc_1105.zip").exists()


def test_build_proc_plain_zip_route(tmp_path: Path):
    db, members = _proc_fixture()
    plain_zip = tmp_path / "ac-gamecode.zip"
    plain_zip.write_bytes(_build_zip_bytes(members))
    out_dir = tmp_path / "out"

    res = family_builder.build_proc_package(
        plain_zip, out_dir, db=db, key=None, platform="macos"
    )
    assert res["success"] is True
    assert res["set"] == "acnc_1105"
    with zipfile.ZipFile(out_dir / "acnc_1105.zip", "r") as zf:
        assert zf.namelist() == ["game/code/" + name for name, _, _ in members]


# -- Parts flow tests ------------------------------------------------------


def test_proc_linux_parts_no_consent(tmp_path: Path, monkeypatch):
    db, members = _proc_fixture()
    kit_rows, _artifacts = _make_fake_linux_kit()
    monkeypatch.setattr(family_recipes, "PYTHON27_KIT_LINUX", kit_rows)

    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"
    parts_root = tmp_path / "parts"

    fetch_calls = []

    def fake_fetcher(url, dest_path, size):
        fetch_calls.append((url, dest_path, size))

    res = family_builder.build_proc_package(
        pkg_path,
        out_dir,
        db=db,
        key=TEST_KEY_STR,
        parts_consent=False,
        parts_root=parts_root,
        fetcher=fake_fetcher,
        platform="linux",
    )
    assert res["success"] is False
    assert fetch_calls == []
    assert not (out_dir / "acnc_1105.zip").exists()
    assert res["parts_needed"] is not None
    assert len(res["parts_needed"]) == 1
    needed = res["parts_needed"][0]
    assert needed["kind"] == "python_kit"
    assert [f["file"] for f in needed["files"]] == [r["file"] for r in kit_rows]
    assert needed["total_bytes"] == sum(r["size"] for r in kit_rows)
    assert "Python 2.7" in res["error"]


def test_proc_linux_parts_with_consent(tmp_path: Path, monkeypatch):
    db, members = _proc_fixture()
    kit_rows, artifacts = _make_fake_linux_kit()
    monkeypatch.setattr(family_recipes, "PYTHON27_KIT_LINUX", kit_rows)
    by_url = {r["url"]: artifacts[r["file"]] for r in kit_rows}

    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"
    parts_root = tmp_path / "parts"

    fetch_calls = []

    def fake_fetcher(url, dest_path, size):
        fetch_calls.append(url)
        Path(dest_path).write_bytes(by_url[url])

    res = family_builder.build_proc_package(
        pkg_path,
        out_dir,
        db=db,
        key=TEST_KEY_STR,
        parts_consent=True,
        parts_root=parts_root,
        fetcher=fake_fetcher,
        platform="linux",
    )
    assert res["success"] is True
    assert res["parts_needed"] is None
    assert len(fetch_calls) == len(kit_rows)
    assert [p["kind"] for p in res["parts_info"]] == ["unity_player"]

    with zipfile.ZipFile(out_dir / "acnc_1105.zip", "r") as zf:
        names = set(zf.namelist())
        assert "player/linux/python/bin/python2.7" in names
        assert "player/linux/python/lib/python2.7/site-packages/yaml/__init__.py" in names
        assert not any(".data" in n for n in names)
        assert "player/linux/python/lib/python2.7/site-packages/OSC.py" in names
        assert "player/linux/python/lib/python2.7/site-packages/licences/pyOSC-lesser.txt" in names
        assert not any("test_osc.py" in n for n in names)
        assert "player/linux/python/sdl2/libSDL2-2.0.so" in names
        assert "player/linux/python/sdl2/licences/pysdl2_dll-LICENSE.txt" in names


def test_proc_linux_parts_beside_package_no_consent_needed(tmp_path: Path, monkeypatch):
    db, members = _proc_fixture()
    kit_rows, artifacts = _make_fake_linux_kit()
    monkeypatch.setattr(family_recipes, "PYTHON27_KIT_LINUX", kit_rows)

    pkg_dir = tmp_path / "downloads"
    pkg_dir.mkdir()
    pkg_path = pkg_dir / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    for fname, data in artifacts.items():
        (pkg_dir / fname).write_bytes(data)

    out_dir = tmp_path / "out"
    parts_root = tmp_path / "parts"
    fetch_calls = []

    def fake_fetcher(url, dest_path, size):
        fetch_calls.append(url)

    res = family_builder.build_proc_package(
        pkg_path,
        out_dir,
        db=db,
        key=TEST_KEY_STR,
        parts_consent=False,
        parts_root=parts_root,
        fetcher=fake_fetcher,
        platform="linux",
    )
    assert res["success"] is True
    assert fetch_calls == []
    with zipfile.ZipFile(out_dir / "acnc_1105.zip", "r") as zf:
        assert "player/linux/python/bin/python2.7" in zf.namelist()
        assert "player/linux/python/sdl2/libSDL2-2.0.so" in zf.namelist()


def test_proc_linux_parts_bad_sha256_fails(tmp_path: Path, monkeypatch):
    db, members = _proc_fixture()
    kit_rows, artifacts = _make_fake_linux_kit()
    monkeypatch.setattr(family_recipes, "PYTHON27_KIT_LINUX", kit_rows)
    by_url = {r["url"]: artifacts[r["file"]] for r in kit_rows}
    first_url = kit_rows[0]["url"]

    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"
    parts_root = tmp_path / "parts"

    def bad_fetcher(url, dest_path, size):
        data = bytearray(by_url[url])
        if url == first_url:
            data[0] ^= 0xFF
        Path(dest_path).write_bytes(bytes(data))

    res = family_builder.build_proc_package(
        pkg_path,
        out_dir,
        db=db,
        key=TEST_KEY_STR,
        parts_consent=True,
        parts_root=parts_root,
        fetcher=bad_fetcher,
        platform="linux",
    )
    assert res["success"] is False
    assert "is not the file VPMU knows" in res["error"]
    assert not (out_dir / "acnc_1105.zip").exists()


def test_proc_macos_parts_do_not_gate(tmp_path: Path, monkeypatch):
    db, members = _proc_fixture()
    kit_rows, _artifacts = _make_fake_linux_kit()
    monkeypatch.setattr(family_recipes, "PYTHON27_KIT_LINUX", kit_rows)

    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"
    parts_root = tmp_path / "parts"

    res = family_builder.build_proc_package(
        pkg_path,
        out_dir,
        db=db,
        key=TEST_KEY_STR,
        parts_consent=False,
        parts_root=parts_root,
        platform="macos",
    )
    assert res["success"] is True
    assert res["parts_needed"] is None
    info_kinds = [p["kind"] for p in res["parts_info"]]
    assert "python_kit" in info_kinds
    assert "unity_player" in info_kinds
    with zipfile.ZipFile(out_dir / "acnc_1105.zip", "r") as zf:
        assert not any(n.startswith("player/") for n in zf.namelist())
