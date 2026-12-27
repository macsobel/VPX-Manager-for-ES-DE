"""Tests for VPMU 1.4.2 / 1.4.3 set shapes and families:
- Spooky Beetlejuice (.beetlejuice, folder="uptest")
- Spooky Texas Chainsaw Massacre (plain gzipped-tar .pkg, key_required=False)
- American Pinball Galactic Tank Force (ProcGame folder="", python="3.14")
- Spooky Looney Tunes (FastGame, .looney, Godot 4.1.2)
- Barrels of Fun Labyrinth (FastGame, .fun, Godot 4.4.1, key_required=True)
- Pinball Brothers Alien 4.0 (PbGame, clonezilla-live-alien40.iso)
"""

import io
import tarfile
import types
import zlib
from pathlib import Path

from backend.services import spike_service
from backend.services.spike import family_builder, set_builder, sets_db


def _crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _make_gzip_tar(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def test_bundled_db_has_all_vpmu_143_sets_and_empty_quarantine():
    db = sets_db.load_database()
    assert db.quarantine == []

    spooky = {s["set"]: s for s in db.SPOOKY_SETS}
    assert "beetlejuice_261119" in spooky
    assert spooky["beetlejuice_261119"]["input_kind"] == "beetlejuice"
    assert spooky["beetlejuice_261119"]["folder"] == "uptest"
    assert spooky["beetlejuice_261119"]["key_required"] is False
    assert spooky["beetlejuice_261119"]["display_layout"] == [{"width": 1280, "height": 720}]

    assert "tcm_121" in spooky
    assert spooky["tcm_121"]["input_kind"] == "pkg"
    assert spooky["tcm_121"]["key_required"] is False
    assert spooky["tcm_121"]["display_layout"] == [{"width": 1280, "height": 720}]
    assert spooky["tcm_121"]["parts"] == [
        {"kind": "unity_player", "detail": "Unity 2019.3.0b10", "approx_mb": 11}
    ]

    proc = {s["set"]: s for s in db.PROC_SETS}
    assert "tank_260727b" in proc
    assert proc["tank_260727b"]["family"] == "american_pinball"
    assert proc["tank_260727b"]["folder"] == ""
    assert proc["tank_260727b"]["python"] == "3.14"
    assert proc["tank_260727b"]["key_required"] is True

    fast = {s["set"]: s for s in db.FAST_SETS}
    assert "looney_261016" in fast
    assert fast["looney_261016"]["family"] == "spooky"
    assert fast["looney_261016"]["input_kind"] == "looney"
    assert fast["looney_261016"]["key_required"] is False
    assert fast["looney_261016"]["godot"] == "4.1.2"

    assert "labyrinth_260130" in fast
    assert fast["labyrinth_260130"]["family"] == "barrels_of_fun"
    assert fast["labyrinth_260130"]["input_kind"] == "fun"
    assert fast["labyrinth_260130"]["key_required"] is True
    assert fast["labyrinth_260130"]["godot"] == "4.4.1"
    assert fast["labyrinth_260130"]["display_layout"] == [
        {"width": 1280, "height": 720},
        {"width": 1280, "height": 390},
    ]

    pb = {s["set"]: s for s in db.PB_SETS}
    assert "alien_40" in pb
    assert pb["alien_40"]["family"] == "pinball_brothers"
    assert pb["alien_40"]["input_kind"] == "iso"
    assert pb["alien_40"]["image"] == "clonezilla-live-alien40.iso"
    assert pb["alien_40"]["key_required"] is False
    assert pb["alien_40"]["display_layout"] == [
        {"width": 1366, "height": 768},
        {"width": 800, "height": 480},
    ]


def test_beetlejuice_identify_and_build(tmp_path):
    ver = b"v2026.11.19.11\n"
    main_bin = b"fake-beetlejuice-elf"
    pkg_path = tmp_path / "v2026.11.19.11.beetlejuice"
    _make_gzip_tar(pkg_path, {"version.txt": ver, "main.x86_64": main_bin})

    fake_db = types.SimpleNamespace(
        SPOOKY_SETS=[
            {
                "set": "beetlejuice_261119",
                "title": "Beetlejuice (2026.11.19)",
                "code": "v2026.11.19.11",
                "folder": "uptest",
                "files": [
                    ("game/code/uptest/version.txt", len(ver), _crc32(ver)),
                    ("game/code/uptest/main.x86_64", len(main_bin), _crc32(main_bin)),
                ],
                "unity": None,
                "family": "spooky",
                "input_kind": "beetlejuice",
                "key_required": False,
                "parts": [],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [{"width": 1280, "height": 720}],
            }
        ],
        PROC_SETS=[],
        FAST_SETS=[],
        PB_SETS=[],
    )

    ident = set_builder.identify_source(pkg_path, db=fake_db)
    assert ident["system"] == "spooky"
    assert ident["source"] == "beetlejuice"
    assert ident["matched_set"] == "beetlejuice_261119"

    out_dir = tmp_path / "roms"
    out_dir.mkdir()
    built = set_builder.build_set(pkg_path, out_dir, db=fake_db)
    assert built["success"], built
    assert built["set"] == "beetlejuice_261119"
    assert (out_dir / "beetlejuice_261119.zip").is_file()


def test_tcm_plain_gzip_pkg_identify_and_build(tmp_path):
    ver = b"tcm-1.21\n"
    main_bin = b"fake-tcm-elf"
    pkg_path = tmp_path / "tcm-1_21.pkg"
    _make_gzip_tar(pkg_path, {"version.txt": ver, "uptest/main.x86_64": main_bin})

    fake_db = types.SimpleNamespace(
        SPOOKY_SETS=[
            {
                "set": "tcm_121",
                "title": "Texas Chainsaw Massacre (v1.21)",
                "code": "tcm-1_21",
                "files": [
                    ("game/code/version.txt", len(ver), _crc32(ver)),
                    ("game/code/uptest/main.x86_64", len(main_bin), _crc32(main_bin)),
                ],
                "unity": None,
                "family": "spooky",
                "input_kind": "pkg",
                "key_required": False,
                "parts": [],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [{"width": 1280, "height": 720}],
            }
        ],
        PROC_SETS=[],
        FAST_SETS=[],
        PB_SETS=[],
    )

    ident = set_builder.identify_source(pkg_path, db=fake_db)
    assert ident["system"] == "spooky"
    assert ident["source"] == "pkg"
    assert ident["matched_set"] == "tcm_121"

    out_dir = tmp_path / "roms"
    out_dir.mkdir()
    built = set_builder.build_set(pkg_path, out_dir, db=fake_db)
    assert built["success"], built
    assert built["set"] == "tcm_121"
    assert (out_dir / "tcm_121.zip").is_file()


def test_proc_match_supports_empty_folder_for_tank():
    entry = {
        "set": "tank_260727b",
        "folder": "",
        "files": [
            ("game/tank/config/tank.yaml", 10, 0x11111111),
            ("game/launcher.py", 20, 0x22222222),
        ],
    }
    code_map = {
        "tank/config/tank.yaml": types.SimpleNamespace(size=10, crc=0x11111111),
        "launcher.py": types.SimpleNamespace(size=20, crc=0x22222222),
    }
    chosen, folder = family_builder._match_proc_code_map(code_map, [entry])
    assert chosen is entry
    assert folder == ""


def test_classify_and_identify_new_vpmu_143_extensions(tmp_path):
    bj = tmp_path / "v2026.11.19.11.beetlejuice"
    bj.write_bytes(b"placeholder")
    assert spike_service.inspect_spike_file(bj)["kind"] == "vpmu_package"
    assert spike_service.inspect_spike_file(bj)["system"] == "spooky"

    looney = tmp_path / "2026.10.16.looney"
    looney.write_bytes(b"placeholder")
    assert spike_service.inspect_spike_file(looney)["kind"] == "vpmu_package"
    assert spike_service.inspect_spike_file(looney)["system"] == "spooky"
    ident_looney = set_builder.identify_source(looney)
    assert ident_looney["matched_set"] == "looney_261016"
    assert ident_looney["system"] == "spooky"

    lab = tmp_path / "lab_20260130.fun"
    lab.write_bytes(b"placeholder")
    assert spike_service.inspect_spike_file(lab)["kind"] == "vpmu_package"
    assert spike_service.inspect_spike_file(lab)["system"] == "barrels_of_fun"
    ident_lab = set_builder.identify_source(lab)
    assert ident_lab["matched_set"] == "labyrinth_260130"
    assert ident_lab["system"] == "barrels_of_fun"

    alien = tmp_path / "clonezilla-live-alien40.iso"
    alien.write_bytes(b"\x00" * 0x8001 + b"CD001")
    assert spike_service.inspect_spike_file(alien)["kind"] == "vpmu_package"
    assert spike_service.inspect_spike_file(alien)["system"] == "pinball_brothers"
    ident_alien = set_builder.identify_source(alien)
    assert ident_alien["matched_set"] == "alien_40"
    assert ident_alien["system"] == "pinball_brothers"

    # Unknown ISO 9660 disc images still get the non-Stern warning.
    unknown_iso = tmp_path / "random-disc.iso"
    unknown_iso.write_bytes(b"\x00" * 0x8001 + b"CD001")
    info_unknown = spike_service.inspect_spike_file(unknown_iso)
    assert info_unknown["kind"] == "other"
    assert "ISO 9660" in info_unknown["detail"]

    # set_entry finds every new set across all tables.
    for set_name in (
        "beetlejuice_261119",
        "tcm_121",
        "tank_260727b",
        "looney_261016",
        "labyrinth_260130",
        "alien_40",
    ):
        assert set_builder.set_entry(set_name) is not None
