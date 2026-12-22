"""Tests for the Stern Spike / VPMU service (backend/services/spike_service.py).

All fixtures are synthetic: zips built in tmp dirs with made-up file
names and dummy bytes. No real ROM sets, SD-card images, or table files
are used anywhere in these tests.
"""

import zipfile
from pathlib import Path

import pytest

from backend.services.spike_service import (
    _required_set_from_check,
    check_wiring,
    convert_table,
    inspect_spike_file,
    load_maps,
    parse_stern_filename,
    place_set,
    table_spike_status,
)

STERN_LE = "star_wars_le-1_31_0.Release.8G.sdcard.raw.zip"
STERN_NO_EDITION = "star_wars-1_31_0.Release.8G.sdcard.raw.zip"


# ── Helpers ─────────────────────────────────────────────────────────


def _field(obj, *names):
    """First present field of a dict (or attribute of an object)."""
    for name in names:
        if isinstance(obj, dict) and obj.get(name) is not None:
            return obj[name]
        if not isinstance(obj, dict) and getattr(obj, name, None) is not None:
            return getattr(obj, name)
    return None


def _map_title(result):
    m = _field(result, "map")
    if isinstance(m, dict):
        return _field(m, "title", "name")
    if isinstance(m, (str, Path)):
        # A map path or file name: star_wars_le.shadow.json -> star_wars_le
        return Path(m).name.split(".")[0]
    return m


def _required_set(result):
    direct = _field(result, "required_set", "set", "required")
    if direct:
        return direct
    m = _field(result, "map")
    if isinstance(m, dict):
        vpmu = m.get("vpmu") or {}
        return vpmu.get("set") or _field(m, "set", "required_set")
    return None


def make_zip(path: Path, entries: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def make_set_zip(path: Path, game_id: str = "test_game_le") -> Path:
    """A synthetic Stern 'set' zip: games/<game_id>/... + VERSION.txt."""
    return make_zip(
        path,
        {
            f"games/{game_id}/somefile.bin": b"synthetic game bytes",
            "usr/local/spike/VERSION.txt": "0.0.0-synthetic\n",
        },
    )


# ── parse_stern_filename ────────────────────────────────────────────


def test_parse_stern_filename_with_edition():
    result = parse_stern_filename(STERN_LE)
    assert result is not None
    assert _field(result, "game", "game_name", "name") == "star_wars"
    assert _field(result, "edition") == "le"
    assert _field(result, "version") == "1.31.0"


def test_parse_stern_filename_without_edition():
    result = parse_stern_filename(STERN_NO_EDITION)
    assert result is not None
    assert _field(result, "game", "game_name", "name") == "star_wars"
    # No edition segment: edition must be absent/empty, never invented.
    edition = result.get("edition") if isinstance(result, dict) else getattr(result, "edition", None)
    assert edition in (None, "")
    assert _field(result, "version") == "1.31.0"


@pytest.mark.parametrize("name", ["taf_l7.zip", "some_table_v1.2.zip"])
def test_parse_stern_filename_rejects_non_stern_names(name):
    assert parse_stern_filename(name) is None


# ── inspect_spike_file ──────────────────────────────────────────────


def test_inspect_set_zip(tmp_path):
    path = make_set_zip(tmp_path / "download.zip")
    result = inspect_spike_file(path)
    assert result["kind"] == "set_zip"
    assert result["game_id"] == "test_game_le"


def test_inspect_plain_rom_zip_is_not_a_set_zip(tmp_path):
    path = make_zip(
        tmp_path / "roms.zip",
        {"cpu.bin": b"\x00" * 64, "sound.bin": b"\x01" * 64},
    )
    result = inspect_spike_file(path)
    assert result["kind"] == "rom_zip"
    assert result["kind"] != "set_zip"


def test_inspect_stern_sd_image_zip(tmp_path):
    path = make_zip(
        tmp_path / STERN_LE,
        {"star_wars_le-1_31_0.Release.8G.sdcard.raw": b"synthetic raw bytes"},
    )
    result = inspect_spike_file(path)
    assert result["kind"] == "sd_image"


# ── load_maps / check_wiring (real vendored maps) ───────────────────


def test_load_maps_includes_star_wars_le():
    maps = load_maps()
    if isinstance(maps, dict):
        haystack = list(maps.keys()) + [
            str(v.get("title")) for v in maps.values() if isinstance(v, dict)
        ]
    else:
        haystack = [
            str(_field(m, "title", "name")) if not isinstance(m, str) else m
            for m in maps
        ]
    assert any("star_wars_le" in h for h in haystack)


def test_check_wiring_convertible_star_wars_le():
    # Both of the vendored star_wars_le map's detect words.
    script = (
        "' Star Wars LE (Stern 2017) v0.8 VR TFC MOD by TreeFarmerCharlie\n"
        'Const cGameName = "swars"\n'
        "Sub BigTieInit\nEnd Sub\n"
    )
    result = check_wiring(script)
    assert result["wiring"] == "convertible"
    assert _map_title(result) == "star_wars_le"
    assert _required_set(result) == "swars_131h"


def test_check_wiring_already_wired():
    script = (
        'Const cGameName = "swars_131h"\n'
        'LoadVPMALT "", "spike2.vbs", 3.61\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "wired"


def test_check_wiring_vpmu_controller_form_is_wired():
    # VPMU 1.2.16's way: the table makes the plugin's controller and names
    # its game; no system script file is loaded at all.
    script = (
        'Const cGameName = "tmnt_159"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "wired"
    assert result["system"] == "spike2"
    assert result["c_game_name"] == "tmnt_159"


def test_check_wiring_vpmu_controller_form_cgc_is_wired():
    # The script patcher's new CGC output classifies exactly like the old
    # LoadVPMALT cgc.vbs form: wired.
    script = (
        'Const cGameName = "pulpf_102"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "wired"
    assert result["c_game_name"] == "pulpf_102"


def test_check_wiring_unsupported_random_script():
    script = "' A table with nothing Spike about it\nConst SomeNumber = 42\n"
    result = check_wiring(script)
    assert result["wiring"] == "unsupported"


def test_check_wiring_extracts_c_game_name():
    script = 'Option Explicit\nConst cGameName = "dpool_116"\nLoadVPM "", "spike2.vbs", 3.61\n'
    result = check_wiring(script)
    assert _field(result, "c_game_name", "cGameName", "game_name") == "dpool_116"


def test_check_wiring_scriptless_spooky_is_wired():
    script = (
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
        'Controller.GameName = "evildead_261030"\n'
        "Controller.Run\n"
    )
    result = check_wiring(script)
    assert result["wiring"] == "wired"
    assert result["c_game_name"] == "evildead_261030"
    assert _required_set_from_check(result) == "evildead_261030"


def test_check_wiring_scriptless_american_pinball_is_wired():
    script = (
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
        'Controller.GameName = "houdini_211025"\n'
        "Controller.Run\n"
    )
    result = check_wiring(script)
    assert result["wiring"] == "wired"
    assert result["c_game_name"] == "houdini_211025"


def test_check_wiring_variable_controller_gamename_keeps_c_game_name():
    script = (
        'Const cGameName = "dpool_116"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
        "Controller.GameName = cGameName\n"
        "Controller.Run\n"
    )
    result = check_wiring(script)
    assert result["wiring"] == "wired"
    assert result["c_game_name"] == "dpool_116"


# ── place_set ───────────────────────────────────────────────────────


def test_place_set_moves_zip_into_pinmame_roms(tmp_path):
    # A set zip whose games/<id> is a known map title (star_wars_le)
    # places under that map's set name: pinmame/roms/swars_131h.zip.
    table = tmp_path / "Some Table (Stern 2020)"
    table.mkdir()
    make_set_zip(table / "star_wars_le.zip", game_id="star_wars_le")

    result = place_set(table, "star_wars_le.zip")

    assert result["success"] is True
    assert result["set"] == "swars_131h"
    assert (table / "pinmame" / "roms" / "swars_131h.zip").is_file()


def test_place_set_does_not_overwrite_existing_target(tmp_path):
    table = tmp_path / "Some Table (Stern 2020)"
    table.mkdir()
    source = make_set_zip(table / "star_wars_le.zip", game_id="star_wars_le")
    original_bytes = source.read_bytes()

    place_set(table, "star_wars_le.zip")
    target = table / "pinmame" / "roms" / "swars_131h.zip"
    assert target.read_bytes() == original_bytes

    # A second, different copy in the folder root must not replace it.
    make_zip(
        table / "star_wars_le.zip",
        {
            "games/star_wars_le/somefile.bin": b"DIFFERENT synthetic bytes",
            "usr/local/spike/VERSION.txt": "9.9.9-synthetic\n",
        },
    )
    result = place_set(table, "star_wars_le.zip")
    assert result["success"] is False
    assert target.read_bytes() == original_bytes


# ── table_spike_status / convert_table (synthetic, no real .vpx) ───


def _table_with_sidecar_script(tmp_path, script_text):
    """A dummy .vpx (never parsed: the .vbs sidecar wins, as in VPX)
    plus a sidecar script, so status/convert logic runs synthetically."""
    table = tmp_path / "Sidecar Table (Stern 2020)"
    table.mkdir()
    (table / "Sidecar Table.vpx").write_bytes(b"not a real vpx file")
    (table / "Sidecar Table.vbs").write_text(script_text, encoding="utf-8")
    return table


def test_status_wired_table_requires_its_c_game_name_set(tmp_path):
    table = _table_with_sidecar_script(
        tmp_path,
        'Const cGameName = "swars_131h"\nLoadVPMALT "", "spike2.vbs", 3.61\n',
    )
    status = table_spike_status(table)
    assert status["relevant"] is True
    assert status["script"]["wiring"] == "wired"
    assert status["script"]["c_game_name"] == "swars_131h"
    assert status["required_set"] == "swars_131h"
    assert status["set_status"] == "missing"


def test_convert_table_no_vpx_reports_not_found(tmp_path):
    result = convert_table(tmp_path / "Empty Table")
    assert result["success"] is False
    assert "No .vpx" in result["message"]


def test_convert_table_refuses_already_wired_table(tmp_path):
    table = _table_with_sidecar_script(
        tmp_path,
        'Const cGameName = "swars_131h"\nLoadVPMALT "", "spike2.vbs", 3.61\n',
    )
    result = convert_table(table)
    assert result["success"] is False
    assert "already wired" in result["message"]


# ── Conversion end-to-end ───────────────────────────────────────────

# Building a synthetic .vpx fixture requires creating an OLE compound
# file, which the vendored patcher (like upstream vpmu-patcher) does via
# pywin32's pythoncom structured storage — Windows-only. That is the
# same reason the upstream Table test cannot run in this environment
# (see the Part 1 run of the vendored upstream suite). Conversion is
# therefore covered by the upstream patcher's own Convert/Script tests,
# run against the vendored copy, rather than by a fake fixture here.
@pytest.mark.skip(
    reason="Synthetic .vpx creation needs pywin32 structured storage "
    "(Windows-only); conversion is covered by the upstream patcher "
    "suite run against the vendored copy."
)
def test_convert_table_end_to_end_synthetic():
    from backend.services.spike_service import convert_table

    convert_table(None)  # pragma: no cover - never reached while skipped
