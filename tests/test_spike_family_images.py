"""Tests for Chicago Gaming and Pedretti set builders in family_builder.py.

Synthetic fixtures only: tiny ext2 filesystems assembled with Ext2Writer,
wrapped in MBR disk images (including nested eMMC images inside card
filesystems), small .code gzipped tarballs, and injected SimpleNamespace
databases with monkeypatched family_recipes tables.
"""

import io
import struct
import sys
import tarfile
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

from test_spike_set_builder import SECTOR, Ext2Writer  # noqa: E402

from backend.services.spike import family_builder, family_recipes  # noqa: E402


def _crc(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _mbr_image(fs_bytes: bytes, start_sector: int = 2048) -> bytes:
    """Wrap an ext2 filesystem image in a single-partition MBR disk image."""
    pad_rem = len(fs_bytes) % SECTOR
    if pad_rem:
        fs_bytes = fs_bytes + b"\x00" * (SECTOR - pad_rem)
    sector_count = len(fs_bytes) // SECTOR
    total_bytes = (start_sector + sector_count) * SECTOR
    img = bytearray(total_bytes)
    img[start_sector * SECTOR : start_sector * SECTOR + len(fs_bytes)] = fs_bytes
    entry = struct.pack(
        "<B3sB3sII",
        0,
        b"\x00\x02\x00",
        0x83,
        b"\x00\x02\x00",
        start_sector,
        sector_count,
    )
    img[446:462] = entry
    img[510:512] = b"\x55\xaa"
    return bytes(img)


def _outer_ext2() -> Ext2Writer:
    """Ext2Writer with enough blocks to store a nested MBR image."""
    fs = Ext2Writer(extents=True)
    fs.TOTAL_BLOCKS = 2048
    return fs


def _write_tar_gz(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _ihex_line(rec_type: int, addr: int, data: bytes) -> bytes:
    count = len(data)
    body = bytes([count, (addr >> 8) & 0xFF, addr & 0xFF, rec_type]) + data
    checksum = (-sum(body)) & 0xFF
    return b":" + (body + bytes([checksum])).hex().upper().encode("ascii") + b"\n"


def _make_ihex(base_addr: int, payload: bytes) -> bytes:
    """Encode payload starting at base_addr into Intel HEX records."""
    lines = []
    upper = base_addr >> 16
    if upper:
        lines.append(_ihex_line(4, 0, struct.pack(">H", upper)))
    offset = 0
    while offset < len(payload):
        addr = base_addr + offset
        cur_upper = addr >> 16
        if cur_upper != upper:
            upper = cur_upper
            lines.append(_ihex_line(4, 0, struct.pack(">H", upper)))
        chunk = payload[offset : offset + 16]
        lines.append(_ihex_line(0, addr & 0xFFFF, chunk))
        offset += len(chunk)
    lines.append(_ihex_line(1, 0, b""))
    return b"".join(lines)


def _meta(family: str, input_kind: str) -> dict:
    return {
        "family": family,
        "input_kind": input_kind,
        "key_required": False,
        "parts": [],
        "playable": {"windows": True, "macos": True, "linux": True},
        "display_layout": [],
    }


# -- Chicago Gaming tests --------------------------------------------------


def _pulpf_attempt():
    return {
        "sets": ["pulpf_102", "pulpf_104"],
        "emmc": "emmc.img",
        "program": "/home/ubuntu/pin/pin",
        "data_dir": "/home/ubuntu/pin/data",
        "data_suffix": ".bnk",
        "data_what": "sound banks",
        "recursive": False,
        "skip": [],
        "skip_suffix": [],
        "more_data": [],
    }


def _pulpf_db(prog102, prog104, shared_lib, only102):
    return SimpleNamespace(
        CGC_SETS=[
            {
                "set": "pulpf_102",
                "title": "Pulp Fiction 1.02",
                "code": "code 1.02",
                "roms": "pf102",
                **_meta("cgc", "card_image"),
            },
            {
                "set": "pulpf_104",
                "title": "Pulp Fiction 1.04",
                "code": "code 1.04",
                "roms": "pf104",
                **_meta("cgc", "card_image"),
            },
        ],
        CGC_ROMS={
            "pf102": [
                ("/home/ubuntu/pin/pin", len(prog102), _crc(prog102)),
                ("/lib/libfoo.so", len(shared_lib), _crc(shared_lib)),
                ("/lib/libold102.so", len(only102), _crc(only102)),
            ],
            "pf104": [
                ("/home/ubuntu/pin/pin", len(prog104), _crc(prog104)),
                ("/lib/libfoo.so", len(shared_lib), _crc(shared_lib)),
            ],
        },
    )


def test_cgc_direct_dump_builds_and_applies_suffix_rule(tmp_path, monkeypatch):
    prog102 = b"pulpf-102-bin" * 10
    prog104 = b"pulpf-104-binary-longer" * 10
    shared_lib = b"shared-lib-bytes" * 8
    only102 = b"only-102-lib" * 5
    bnk_data = b"SOUND-BANK-DATA"
    txt_data = b"readme text"

    monkeypatch.setattr(family_recipes, "CGC_ATTEMPTS", [_pulpf_attempt()])
    db = _pulpf_db(prog102, prog104, shared_lib, only102)

    fs = Ext2Writer()
    fs.add_file("/home/ubuntu/pin/pin", prog102)
    fs.add_file("/lib/libfoo.so", shared_lib)
    fs.add_file("/lib/libold102.so", only102)
    fs.add_file("/home/ubuntu/pin/data/music.bnk", bnk_data)
    fs.add_file("/home/ubuntu/pin/data/notes.txt", txt_data)
    fs.add_file("/home/ubuntu/pin/data/UPPER.BNK", b"case-sensitive-skip")

    img_path = tmp_path / "emmc_dump.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    out_dir = tmp_path / "out"
    res = family_builder.build_cgc_image(img_path, out_dir, db=db)
    assert res["success"], res
    assert res["system"] == "cgc"
    assert res["set"] == "pulpf_102"
    assert res["notes"] == []

    zip_path = out_dir / "pulpf_102.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert names == [
            "root/home/ubuntu/pin/data/music.bnk",
            "root/home/ubuntu/pin/pin",
            "root/lib/libfoo.so",
            "root/lib/libold102.so",
        ]
        assert zf.read("root/home/ubuntu/pin/pin") == prog102
        assert zf.read("root/home/ubuntu/pin/data/music.bnk") == bnk_data


def test_cgc_nested_emmc_in_card_root(tmp_path, monkeypatch):
    prog102 = b"pulpf-102-bin" * 10
    prog104 = b"pulpf-104-binary-longer" * 10
    shared_lib = b"shared-lib-bytes" * 8
    only102 = b"only-102-lib" * 5
    bnk_data = b"NESTED-BANK"

    monkeypatch.setattr(family_recipes, "CGC_ATTEMPTS", [_pulpf_attempt()])
    db = _pulpf_db(prog102, prog104, shared_lib, only102)

    inner_fs = Ext2Writer()
    inner_fs.add_file("/home/ubuntu/pin/pin", prog102)
    inner_fs.add_file("/lib/libfoo.so", shared_lib)
    inner_fs.add_file("/lib/libold102.so", only102)
    inner_fs.add_file("/home/ubuntu/pin/data/sfx.bnk", bnk_data)
    inner_mbr = _mbr_image(inner_fs.render())

    outer_fs = _outer_ext2()
    outer_fs.add_file("/emmc.img", inner_mbr)
    card_path = tmp_path / "card.img"
    card_path.write_bytes(_mbr_image(outer_fs.render()))

    out_dir = tmp_path / "out"
    res = family_builder.build_cgc_image(card_path, out_dir, db=db)
    assert res["success"], res
    assert res["set"] == "pulpf_102"
    with zipfile.ZipFile(out_dir / "pulpf_102.zip") as zf:
        assert "root/home/ubuntu/pin/pin" in zf.namelist()
        assert zf.read("root/home/ubuntu/pin/data/sfx.bnk") == bnk_data


def test_cgc_ccr_117_nested_path_and_recursive_skip(tmp_path, monkeypatch):
    ccr115_attempt = {
        "sets": ["ccr_115"],
        "emmc": "emmc.img",
        "program": "/home/debian/pin/pin",
        "data_dir": "/home/debian/pin/ccdata",
        "data_suffix": "",
        "data_what": "data files",
        "recursive": True,
        "skip": ["desktop.ini"],
        "skip_suffix": [],
        "more_data": [],
    }
    ccr117_attempt = {
        "sets": ["ccr_117"],
        "emmc": "/opt/pinstall/emmc.img",
        "program": "/opt/pin/pin",
        "data_dir": "/opt/pin/ccdata",
        "data_suffix": "",
        "data_what": "data files",
        "recursive": True,
        "skip": ["desktop.ini"],
        "skip_suffix": [],
        "more_data": [],
    }
    monkeypatch.setattr(
        family_recipes, "CGC_ATTEMPTS", [ccr115_attempt, ccr117_attempt]
    )

    pin117 = b"ccr-117-program" * 12
    db = SimpleNamespace(
        CGC_SETS=[
            {
                "set": "ccr_115",
                "title": "Cactus Canyon 1.15 (Saloon)",
                "code": "code 1.15",
                "roms": "cc115",
                **_meta("cgc", "card_image"),
            },
            {
                "set": "ccr_117",
                "title": "Cactus Canyon 1.1.7 (Saloon)",
                "code": "code 1.1.7",
                "roms": "cc117",
                **_meta("cgc", "card_image"),
            },
        ],
        CGC_ROMS={
            "cc115": [("/home/debian/pin/pin", 10, 0)],
            "cc117": [("/opt/pin/pin", len(pin117), _crc(pin117))],
        },
    )

    inner_fs = Ext2Writer()
    inner_fs.add_file("/opt/pin/pin", pin117)
    inner_fs.add_file("/opt/pin/ccdata/sub/asset.dat", b"asset-bytes")
    inner_fs.add_file("/opt/pin/ccdata/Desktop.INI", b"skip-me")
    inner_mbr = _mbr_image(inner_fs.render())

    outer_fs = _outer_ext2()
    outer_fs.add_file("/opt/pinstall/emmc.img", inner_mbr)
    card_path = tmp_path / "ccr117_card.img"
    card_path.write_bytes(_mbr_image(outer_fs.render()))

    out_dir = tmp_path / "out"
    res = family_builder.build_cgc_image(card_path, out_dir, db=db)
    assert res["success"], res
    assert res["set"] == "ccr_117"
    with zipfile.ZipFile(out_dir / "ccr_117.zip") as zf:
        assert zf.namelist() == [
            "root/opt/pin/ccdata/sub/asset.dat",
            "root/opt/pin/pin",
        ]


def test_cgc_two_codes_selects_104_and_excludes_102_only_rom(
    tmp_path, monkeypatch
):
    prog102 = b"pulpf-102-bin" * 10
    prog104 = b"pulpf-104-binary-longer" * 10
    shared_lib = b"shared-lib-bytes" * 8
    only102 = b"only-102-lib" * 5

    monkeypatch.setattr(family_recipes, "CGC_ATTEMPTS", [_pulpf_attempt()])
    db = _pulpf_db(prog102, prog104, shared_lib, only102)

    fs = Ext2Writer()
    fs.add_file("/home/ubuntu/pin/pin", prog104)
    fs.add_file("/lib/libfoo.so", shared_lib)
    # Present on disk, but belongs only to pulpf_102 and must be excluded.
    fs.add_file("/lib/libold102.so", only102)
    fs.add_file("/home/ubuntu/pin/data/a.bnk", b"bank")

    img_path = tmp_path / "pulpf104.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    out_dir = tmp_path / "out"
    res = family_builder.build_cgc_image(img_path, out_dir, db=db)
    assert res["success"], res
    assert res["set"] == "pulpf_104"
    with zipfile.ZipFile(out_dir / "pulpf_104.zip") as zf:
        names = zf.namelist()
        assert "root/lib/libold102.so" not in names
        assert names == [
            "root/home/ubuntu/pin/data/a.bnk",
            "root/home/ubuntu/pin/pin",
            "root/lib/libfoo.so",
        ]


def test_cgc_corrupted_rom_fails_crc(tmp_path, monkeypatch):
    prog102 = b"pulpf-102-bin" * 10
    prog104 = b"pulpf-104-binary-longer" * 10
    shared_lib = b"shared-lib-bytes" * 8
    only102 = b"only-102-lib" * 5

    monkeypatch.setattr(family_recipes, "CGC_ATTEMPTS", [_pulpf_attempt()])
    db = _pulpf_db(prog102, prog104, shared_lib, only102)

    corrupted_lib = b"X" + shared_lib[1:]
    fs = Ext2Writer()
    fs.add_file("/home/ubuntu/pin/pin", prog104)
    fs.add_file("/lib/libfoo.so", corrupted_lib)

    img_path = tmp_path / "corrupt.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    res = family_builder.build_cgc_image(img_path, tmp_path / "out", db=db)
    assert not res["success"]
    assert "The files do not match the set." in res["error"]
    assert "pulpf_104" in res["error"]


def test_cgc_missing_rom_names_missing_path(tmp_path, monkeypatch):
    prog102 = b"pulpf-102-bin" * 10
    prog104 = b"pulpf-104-binary-longer" * 10
    shared_lib = b"shared-lib-bytes" * 8
    only102 = b"only-102-lib" * 5

    monkeypatch.setattr(family_recipes, "CGC_ATTEMPTS", [_pulpf_attempt()])
    db = _pulpf_db(prog102, prog104, shared_lib, only102)

    fs = Ext2Writer()
    fs.add_file("/home/ubuntu/pin/pin", prog104)
    # /lib/libfoo.so intentionally omitted.

    img_path = tmp_path / "missing_rom.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    res = family_builder.build_cgc_image(img_path, tmp_path / "out", db=db)
    assert not res["success"]
    assert "/lib/libfoo.so" in res["error"]
    assert "pulpf_104" in res["error"]


# -- TOTAN card image tests ------------------------------------------------


def _totan_fixture_files():
    files = {"/home/pi/pp/pp": b"totan-main-program" * 10}
    for idx in range(1, 12):
        files[f"/home/pi/pp/file_{idx:02d}.bin"] = (
            f"totan-data-{idx}".encode("ascii") * 4
        )
    return files


def _totan_db(files_map):
    return SimpleNamespace(
        PEDRETTI_SETS=[
            {
                "set": "totanr_0992",
                "title": "Tales of the Arabian Nights (Pedretti remake, 0.9.92)",
                "code": "0.9.92",
                "roms": "totan_files",
                **_meta("pedretti", "card_image"),
            }
        ],
        TOTAN_FILES=[
            (path, len(data), _crc(data)) for path, data in files_map.items()
        ],
    )


def test_totan_builds_all_12_files(tmp_path):
    files_map = _totan_fixture_files()
    assert len(files_map) == 12
    db = _totan_db(files_map)

    fs = Ext2Writer()
    for path, data in files_map.items():
        fs.add_file(path, data)
    img_path = tmp_path / "totan.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    out_dir = tmp_path / "out"
    res = family_builder.build_totan_image(img_path, out_dir, db=db)
    assert res["success"], res
    assert res["system"] == "pedretti"
    assert res["set"] == "totanr_0992"
    assert res["file_count"] == 12

    with zipfile.ZipFile(out_dir / "totanr_0992.zip") as zf:
        expected_arcnames = sorted("root" + p for p in files_map)
        assert zf.namelist() == expected_arcnames
        assert zf.read("root/home/pi/pp/pp") == files_map["/home/pi/pp/pp"]


def test_totan_wrong_size_fails_with_size_message(tmp_path):
    files_map = _totan_fixture_files()
    db = _totan_db(files_map)

    fs = Ext2Writer()
    for path, data in files_map.items():
        if path == "/home/pi/pp/file_03.bin":
            fs.add_file(path, data + b"extra")
        else:
            fs.add_file(path, data)
    img_path = tmp_path / "totan_bad_size.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    res = family_builder.build_totan_image(img_path, tmp_path / "out", db=db)
    assert not res["success"]
    assert "/home/pi/pp/file_03.bin" in res["error"]
    assert "bytes here and" in res["error"]
    assert "0.9.92" in res["error"]


def test_totan_missing_program_fails_with_no_program_message(tmp_path):
    files_map = _totan_fixture_files()
    db = _totan_db(files_map)

    fs = Ext2Writer()
    fs.add_file("/home/pi/other.txt", b"not totan")
    img_path = tmp_path / "no_totan.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    res = family_builder.build_totan_image(img_path, tmp_path / "out", db=db)
    assert not res["success"]
    assert "No Tales of the Arabian Nights program (/home/pi/pp/pp)" in res["error"]


# -- Pedretti kit (.code + SD card) tests ----------------------------------


def _pedretti_fh2_setup(monkeypatch, classic_bytes):
    ld_linux = b"armhf-loader-bytes" * 8
    libc = b"libc-bytes" * 6
    os_txt = b"os-version-10\n"
    pinterface_v1 = b"pinterface-old" * 5
    pinterface_v2 = b"pinterface-new-11" * 6
    sound1 = b"funhouse-20-sound"
    sound2 = b"funhouse-orig-sound"

    classic_at = 0x10
    classic_size = len(classic_bytes)
    classic_crc = _crc(classic_bytes)

    kit = {
        "card": "sdcard10.zip",
        "packages": ["pinball-fh2-10.code", "pinball-fh2-1010_1.code"],
        "package_start": "",
        "sounds": [
            "update/Funhouse_20.pspack",
            "update/Funhouse_Original.pspack",
        ],
        "firmware": "update/fast/fh_e112_f201.hex",
        "classic_at": classic_at,
        "classic_size": classic_size,
        "classic_crc": classic_crc,
        "classic": "Classic FunHouse ROM present.",
        "no_classic": "Classic FunHouse ROM missing.",
    }
    root_files = [
        "/lib/ld-linux-armhf.so.3",
        "/lib/libc.so.6",
        "/opt/os.txt",
    ]
    monkeypatch.setattr(family_recipes, "PEDRETTI_KITS", {"fh2_11": kit})
    monkeypatch.setattr(family_recipes, "PEDRETTI_ROOT_FILES", root_files)

    db = SimpleNamespace(
        PEDRETTI_SETS=[
            {
                "set": "fh2_11",
                "title": "FunHouse 2.0: Rudy's Nightmare 1.1",
                "code": "code 1.1",
                "roms": "fh2_roms",
                **_meta("pedretti", "code_package"),
            }
        ],
        FH2_ROMS=[
            ("/opt/pinterface", len(pinterface_v2), _crc(pinterface_v2)),
            ("/lib/ld-linux-armhf.so.3", len(ld_linux), _crc(ld_linux)),
        ],
        WW_ROMS=[],
    )

    return {
        "kit": kit,
        "db": db,
        "ld_linux": ld_linux,
        "libc": libc,
        "os_txt": os_txt,
        "pinterface_v1": pinterface_v1,
        "pinterface_v2": pinterface_v2,
        "sound1": sound1,
        "sound2": sound2,
        "classic_at": classic_at,
    }


def _make_fh2_card(path: Path, fx: dict, omit_path: str | None = None) -> Path:
    fs = Ext2Writer()
    card_contents = {
        "/lib/ld-linux-armhf.so.3": fx["ld_linux"],
        "/lib/libc.so.6": fx["libc"],
        "/opt/os.txt": fx["os_txt"],
    }
    for p, data in card_contents.items():
        if p == omit_path:
            continue
        fs.add_file(p, data)
    # Ensure /opt directory exists even when /opt/os.txt is omitted.
    fs.add_dir("/opt")
    path.write_bytes(_mbr_image(fs.render()))
    return path


def test_pedretti_fh2_builds_with_update_overlay_and_classic_notes(
    tmp_path, monkeypatch
):
    classic_bytes = b"FUNHOUSE-L9-CLASSIC-ROM-DATA"
    fx = _pedretti_fh2_setup(monkeypatch, classic_bytes)
    card_path = _make_fh2_card(tmp_path / "sdcard10.img", fx)

    # Firmware Intel HEX carrying the classic bytes at classic_at (0x10).
    fw_payload = (b"\xaa" * fx["classic_at"]) + classic_bytes + b"\xbb\xcc"
    fw_hex_good = _make_ihex(0x08000000, fw_payload)

    pkg_full = _write_tar_gz(
        tmp_path / "pinball-fh2-10.code",
        {
            "update/pinball/pinterface": fx["pinterface_v1"],
            "update/Funhouse_20.pspack": fx["sound1"],
            "update/Funhouse_Original.pspack": fx["sound2"],
            "update/fast/fh_e112_f201.hex": fw_hex_good,
            "update/ignored.txt": b"ignore-me",
        },
    )
    pkg_update = _write_tar_gz(
        tmp_path / "pinball-fh2-1010_1.code",
        {
            "update/pinball/pinterface": fx["pinterface_v2"],
        },
    )

    # Pass update before full to verify full-first ordering.
    out_dir_1 = tmp_path / "out1"
    res1 = family_builder.build_pedretti_set(
        card_path, [pkg_update, pkg_full], out_dir_1, db=fx["db"]
    )
    assert res1["success"], res1
    assert res1["system"] == "pedretti"
    assert res1["set"] == "fh2_11"
    assert fx["kit"]["classic"] in res1["notes"]
    assert fx["kit"]["no_classic"] not in res1["notes"]

    with zipfile.ZipFile(out_dir_1 / "fh2_11.zip") as zf:
        names = zf.namelist()
        assert "root/opt/pinterface" in names
        assert zf.read("root/opt/pinterface") == fx["pinterface_v2"]
        assert "root/mnt/Funhouse_20.pspack" in names
        assert "root/mnt/Funhouse_Original.pspack" in names
        assert zf.read("root/mnt/Funhouse_20.pspack") == fx["sound1"]
        assert "root/update/fast/fh_e112_f201.hex" in names
        assert "root/lib/ld-linux-armhf.so.3" in names
        assert not any("ignored.txt" in n for n in names)

    # Second run: firmware lacks the classic bytes -> no_classic note, still builds.
    fw_hex_bad = _make_ihex(0x08000000, b"\x00" * 64)
    pkg_full_no_classic = _write_tar_gz(
        tmp_path / "pinball-fh2-10.code",
        {
            "update/pinball/pinterface": fx["pinterface_v1"],
            "update/Funhouse_20.pspack": fx["sound1"],
            "update/Funhouse_Original.pspack": fx["sound2"],
            "update/fast/fh_e112_f201.hex": fw_hex_bad,
        },
    )
    out_dir_2 = tmp_path / "out2"
    res2 = family_builder.build_pedretti_set(
        card_path, [pkg_full_no_classic, pkg_update], out_dir_2, db=fx["db"]
    )
    assert res2["success"], res2
    assert fx["kit"]["no_classic"] in res2["notes"]
    assert fx["kit"]["classic"] not in res2["notes"]


def test_pedretti_missing_card_file_names_path(tmp_path, monkeypatch):
    fx = _pedretti_fh2_setup(monkeypatch, b"CLASSIC-DATA")
    card_path = _make_fh2_card(
        tmp_path / "sdcard10.img", fx, omit_path="/lib/libc.so.6"
    )
    pkg_full = _write_tar_gz(
        tmp_path / "pinball-fh2-10.code",
        {"update/pinball/pinterface": fx["pinterface_v2"]},
    )

    res = family_builder.build_pedretti_set(
        card_path, [pkg_full], tmp_path / "out", db=fx["db"]
    )
    assert not res["success"]
    assert "/lib/libc.so.6" in res["error"]


def test_pedretti_missing_packages_fails_with_needs_packages_message(
    tmp_path, monkeypatch
):
    fx = _pedretti_fh2_setup(monkeypatch, b"CLASSIC-DATA")
    card_dir = tmp_path / "card_only"
    card_dir.mkdir()
    card_path = _make_fh2_card(card_dir / "sdcard10.img", fx)

    res = family_builder.build_pedretti_set(
        card_path,
        [],
        tmp_path / "out",
        expected_set="fh2_11",
        db=fx["db"],
    )
    assert not res["success"]
    assert "also needs the game's packages" in res["error"]
    assert "pinball-fh2-10.code" in res["error"]
