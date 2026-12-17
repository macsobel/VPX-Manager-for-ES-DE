"""Tests for the pure-Python MS-CFB v3 writer, _spike2 filenames, and
per-stage pipeline reporting.
"""

import struct
import sys
from pathlib import Path

import olefile
import pytest

from backend.services import spike_service
from backend.services.spike import cfb_writer, nix_layout


def _make_synthetic_vpx(path: Path, script: str, extra_big_stream_size: int = 0):
    """Create a valid minimal signed .vpx compound file using cfb_writer."""
    spike_dir = str(Path(cfb_writer.__file__).resolve().parent)
    if spike_dir not in sys.path:
        sys.path.insert(0, spike_dir)
    # pyrefly: ignore[missing-import]
    from vpmu_patcher import table as _tbl  # ensures upstream is on sys.path
    # pyrefly: ignore[missing-import]
    import vpxfile

    script_bytes = script.encode("utf-8")
    code_payload = struct.pack("<I", len(script_bytes)) + script_bytes
    gamedata = (
        vpxfile.biff_record("SEDT", struct.pack("<I", 1))
        + vpxfile.biff_record("CODE", code_payload)
        + vpxfile.biff_record("ENDB", b"")
    )
    item0 = _tbl.timer_item("ExistingTimer", 10)
    version_bytes = struct.pack("<i", 1080)
    table_name = "Test Table".encode("utf-16-le")

    streams = [
        (("TableInfo", "TableName"), len(table_name), lambda b=table_name: b),
        (("GameStg", "Version"), len(version_bytes), lambda b=version_bytes: b),
        (("GameStg", "GameData"), len(gamedata), lambda b=gamedata: b),
        (("GameStg", "GameItem0"), len(item0), lambda b=item0: b),
        (("GameStg", "MAC"), 16, lambda: b"\x00" * 16),
    ]
    if extra_big_stream_size > 0:
        big = bytes(range(256)) * (extra_big_stream_size // 256)
        streams.append((("GameStg", "Image0"), len(big), lambda b=big: b))

    cfb_writer.write_cfb(path, [("TableInfo",), ("GameStg",)], streams)
    # Sign the synthetic file with its real MD2 MAC
    signed = path.with_suffix(".signed.vpx")
    cfb_writer.write_patched(str(path), str(signed))
    signed.replace(path)
    return path


def test_cfb_writer_roundtrip_and_vpx_mac_verification(tmp_path):
    """Patching a .vpx on macOS/Linux via cfb_writer passes VpxTable.verify()."""
    spike_dir = str(Path(cfb_writer.__file__).resolve().parent)
    if spike_dir not in sys.path:
        sys.path.insert(0, spike_dir)
    # pyrefly: ignore[missing-import]
    from vpmu_patcher import table as vpmu_table
    # pyrefly: ignore[missing-import]
    import vpxfile

    src = _make_synthetic_vpx(tmp_path / "source.vpx", 'Const cGameName = "orig"\n')
    dst = tmp_path / "patched.vpx"

    new_timer = vpmu_table.timer_item("PinMAMETimer", -1)
    new_script = 'Const cGameName = "godzilla_116h"\nLoadVPMALT "", "spike2.vbs", 3.61\n'
    mac = cfb_writer.write_patched(
        str(src),
        str(dst),
        script=new_script,
        new_items=[new_timer],
        streams={"ExtraStream": b"hello-stream" * 500},
    )
    assert len(mac) == 16

    tbl = vpxfile.VpxTable(str(dst))
    try:
        assert tbl.verify() is True
        assert tbl.item_count() == 2
        assert tbl.mac == mac
    finally:
        tbl.ole.close()

    parsed = vpmu_table.Table(str(dst))
    assert "godzilla_116h" in parsed.script
    with olefile.OleFileIO(str(dst)) as ole:
        assert ole.openstream(["GameStg", "ExtraStream"]).read() == b"hello-stream" * 500


def test_cfb_writer_handles_difat_over_109_fat_sectors(tmp_path):
    """Files > 7 MiB require DIFAT sectors (>109 FAT sectors) and must verify."""
    spike_dir = str(Path(cfb_writer.__file__).resolve().parent)
    if spike_dir not in sys.path:
        sys.path.insert(0, spike_dir)
    # pyrefly: ignore[missing-import]
    import vpxfile

    # 8 MiB stream forces ~129 FAT sectors (>109 header DIFAT slots -> DIFAT chain)
    src = _make_synthetic_vpx(
        tmp_path / "big.vpx",
        'Const cGameName = "big"\n',
        extra_big_stream_size=8 * 1024 * 1024,
    )
    dst = tmp_path / "big_patched.vpx"
    cfb_writer.write_patched(str(src), str(dst), script='Const cGameName = "big2"\n')

    tbl = vpxfile.VpxTable(str(dst))
    try:
        assert tbl.verify() is True
    finally:
        tbl.ole.close()
    with olefile.OleFileIO(str(dst)) as ole:
        assert ole.get_size(["GameStg", "Image0"]) == 8 * 1024 * 1024


@pytest.mark.parametrize(
    "filename,game,edition,version",
    [
        ("godzilla_le-1_16_0_spike2.Release.8G.sdcard.raw.zip", "godzilla", "le", "1.16.0"),
        ("foo_fighters_le-1_05_0_spike2.Release.8G.sdcard.raw.zip", "foo_fighters", "le", "1.05.0"),
        ("dungeons_and_dragons_le-1_11_0_spike2.Release.8G.sdcard.raw.zip", "dungeons_and_dragons", "le", "1.11.0"),
        ("king_kong_le-1_01_0_spike2.Release.8G.sdcard.raw.zip", "king_kong", "le", "1.01.0"),
        ("star_wars_le-1_31_0.Release.8G.sdcard.raw.zip", "star_wars", "le", "1.31.0"),
    ],
)
def test_parse_stern_filename_handles_spike2_suffix(filename, game, edition, version):
    parsed = spike_service.parse_stern_filename(filename)
    assert parsed == {"game": game, "edition": edition, "version": version}


def test_pipeline_writes_nix_and_reports_stages_even_if_conversion_fails(
    tmp_path, monkeypatch
):
    import zipfile

    folder = tmp_path / "Godzilla LE"
    folder.mkdir()
    vpx = folder / "Godzilla LE.vpx"
    vpx.write_bytes(b"vpx")
    # Convertible Godzilla LE script (triggers godzilla_le map)
    (folder / "Godzilla LE.vbs").write_text(
        'Const cGameName = "godzilla"\n'
        'LoadVPMALT "", "spike2.vbs", 3.61\n',
        encoding="utf-8",
    )
    roms = folder / "pinmame" / "roms"
    roms.mkdir(parents=True)
    with zipfile.ZipFile(roms / "godzilla_116h.zip", "w") as zf:
        zf.writestr("games/godzilla_le/game", b"x")
        zf.writestr("usr/local/spike/VERSION.txt", "1.16.0\n")

    monkeypatch.setattr(
        spike_service,
        "_check_readiness",
        lambda: {"ready": True, "missing": [], "message": ""},
    )
    # Force table to look convertible and simulate a conversion error
    orig_status = spike_service.table_spike_status

    def fake_status(f):
        st = orig_status(f)
        st["script"] = {
            "c_game_name": "godzilla",
            "wiring": "convertible",
            "map_title": "godzilla_le",
        }
        st["required_set"] = "godzilla_116h"
        st["set_status"] = "present"
        st["is_spike2"] = True
        return st

    monkeypatch.setattr(spike_service, "table_spike_status", fake_status)
    monkeypatch.setattr(
        spike_service,
        "convert_table",
        lambda f: {"success": False, "output_file": None, "message": "boom"},
    )

    res = spike_service.run_spike_pipeline(folder)
    assert res["success"] is False
    # .nix was STILL created even though conversion failed!
    assert vpx.with_suffix(".nix").is_file()
    assert nix_layout.inspect_nix(vpx.with_suffix(".nix"))["valid"] is True
    by_name = {s["name"]: s for s in res["stages"]}
    assert by_name["ROM set"]["status"] == "ok"
    assert by_name["Table conversion"]["status"] == "error"
    assert by_name["ScoreView layout (.nix)"]["status"] == "ok"
