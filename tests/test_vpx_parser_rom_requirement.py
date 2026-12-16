"""ROM-requirement gate: a table only "needs" a ROM when its script
actually drives PinMAME.

Before this gate, VPXParser.process_vpx_table treated ANY
cGameName/GameName/RomName assignment as a required ROM and merged VPS
ROM listings in unconditionally — so original, ROM-free tables (Aaron's
example: Futurama) were flagged "Required" in the ROM slot on the
add/edit table pages. These tests pin the corrected behavior:

- PinMAME-driven script -> its named ROM is reported (with/without VPS).
- ROM-free script -> no ROMs, even when a VPS entry lists some.
- Spike (LoadVPMALT) scripts -> the set name still comes through, so
  the Spike flow on the same ROM card is unaffected.
- Unreadable script -> legacy fallback to the VPS listing is kept.
"""

import pytest

from backend.services import vpx_parser
from backend.services.vpx_parser import VPXParser


# ── Representative scripts ──────────────────────────────────────────

PINMAME_SCRIPT = """\
Option Explicit
Const cGameName = "afm_113b"
LoadVPM "01210000", "VPinMAME.dll"
Sub Table_Init
    With Controller
        .GameName = cGameName
        .Run
    End With
End Sub
"""

PINMAME_CONTROLLER_ONLY_SCRIPT = """\
Option Explicit
Dim Controller
Set Controller = CreateObject("VPinMAME.Controller")
Controller.GameName = "mm_109c"
Controller.Run
"""

# Futurama-style original: keeps GameName-style variables for its own
# bookkeeping (high scores / B2S), never loads PinMAME.
ORIGINAL_SCRIPT = """\
Option Explicit
Const cGameName = "futurama"
Dim GameName
GameName = "futurama"
Dim B2SController
Set B2SController = CreateObject("B2S.Server")
Sub Table_Init
    SaveHighScores
End Sub
"""

# Wired Stern Spike 2 script (VPMU): the "ROM" is the built set.
SPIKE_SCRIPT = """\
Option Explicit
Const cGameName = "swars_131h"
LoadVPMALT "", "spike2.vbs", 3.61
"""


# ── uses_pinmame / rom_names_from_script ────────────────────────────


@pytest.mark.parametrize(
    "script",
    [PINMAME_SCRIPT, PINMAME_CONTROLLER_ONLY_SCRIPT, SPIKE_SCRIPT],
)
def test_uses_pinmame_true_for_pinmame_driven_scripts(script):
    assert VPXParser.uses_pinmame(script) is True


def test_uses_pinmame_false_for_original_table():
    assert VPXParser.uses_pinmame(ORIGINAL_SCRIPT) is False


def test_uses_pinmame_false_for_empty_script():
    assert VPXParser.uses_pinmame("") is False
    assert VPXParser.uses_pinmame(None) is False


def test_rom_names_from_script_literal_and_indirection():
    assert VPXParser.rom_names_from_script(PINMAME_SCRIPT) == ["afm_113b"]
    assert VPXParser.rom_names_from_script(
        PINMAME_CONTROLLER_ONLY_SCRIPT
    ) == ["mm_109c"]
    assert VPXParser.rom_names_from_script(SPIKE_SCRIPT) == ["swars_131h"]


# ── process_vpx_table end to end (sidecar script wins, as in VPX) ───


@pytest.fixture
def table_factory(tmp_path, monkeypatch):
    """Build a dummy .vpx + .vbs sidecar and run process_vpx_table."""
    monkeypatch.setattr(vpx_parser.olefile, "isOleFile", lambda p: True)

    def make(script_text, vps_roms=None):
        vpx = tmp_path / "Some Table.vpx"
        vpx.write_bytes(b"dummy-vpx")
        if script_text is not None:
            (tmp_path / "Some Table.vbs").write_text(
                script_text, encoding="utf-8"
            )
        vps_id = None
        if vps_roms is not None:
            from backend.services import vps_matcher

            monkeypatch.setattr(
                vps_matcher.vps_matcher,
                "get_roms_by_vps_id",
                lambda vid: vps_roms,
            )
            vps_id = "vps-fixture-id"
        return VPXParser.process_vpx_table(vpx, extract_sidecar=False, vps_id=vps_id)

    return make


def _versions(roms):
    return [r.get("version") if isinstance(r, dict) else r for r in roms]


def test_pinmame_table_reports_its_rom(table_factory):
    roms = table_factory(PINMAME_SCRIPT)
    assert _versions(roms) == ["afm_113b"]


def test_pinmame_table_merges_vps_roms_without_duplicates(table_factory):
    roms = table_factory(
        PINMAME_SCRIPT,
        vps_roms=[{"version": "afm_113b", "url": "https://example.invalid/afm"}],
    )
    assert _versions(roms) == ["afm_113b"]
    # The VPS entry (with its download URL) is the one kept.
    assert roms[0]["url"] == "https://example.invalid/afm"


def test_pinmame_table_with_vps_only_name(table_factory):
    script = 'LoadVPM "01210000", "VPinMAME.dll"\n'
    roms = table_factory(script, vps_roms=[{"version": "tz_94h", "url": ""}])
    assert _versions(roms) == ["tz_94h"]


def test_original_table_needs_no_rom(table_factory):
    assert table_factory(ORIGINAL_SCRIPT) == []


def test_original_table_ignores_vps_rom_listing(table_factory):
    """The headline fix: a VPS romFiles entry must not make a ROM-free
    table's ROM slot Required."""
    roms = table_factory(
        ORIGINAL_SCRIPT,
        vps_roms=[{"version": "futurama", "url": "https://example.invalid/f"}],
    )
    assert roms == []


def test_spike_table_set_still_detected(table_factory):
    """Spike regression: a wired Spike script's set name still flows
    through ROM detection (the Spike guidance/classification on the
    same ROM card keys off it and off spike_expected as before)."""
    roms = table_factory(SPIKE_SCRIPT)
    assert _versions(roms) == ["swars_131h"]

    from backend.services import spike_service

    expected = spike_service.expected_for_script(SPIKE_SCRIPT)
    assert expected is not None and expected["set"] == "swars_131h"


def test_unreadable_script_falls_back_to_vps_listing(tmp_path, monkeypatch):
    """No readable script -> the table cannot be judged, so the legacy
    VPS-listing behavior is preserved."""
    monkeypatch.setattr(vpx_parser.olefile, "isOleFile", lambda p: True)

    def _no_ole(path):
        raise OSError("not an OLE file")

    monkeypatch.setattr(vpx_parser.olefile, "OleFileIO", _no_ole)

    from backend.services import vps_matcher

    monkeypatch.setattr(
        vps_matcher.vps_matcher,
        "get_roms_by_vps_id",
        lambda vid: [{"version": "fallback_rom", "url": ""}],
    )

    vpx = tmp_path / "Unreadable.vpx"
    vpx.write_bytes(b"junk")
    roms = VPXParser.process_vpx_table(
        vpx, extract_sidecar=False, vps_id="vps-fixture-id"
    )
    assert _versions(roms) == ["fallback_rom"]


def test_detect_rom_follows_the_same_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(vpx_parser.olefile, "isOleFile", lambda p: True)

    pinmame = tmp_path / "PinMAME Table.vpx"
    pinmame.write_bytes(b"dummy")
    (tmp_path / "PinMAME Table.vbs").write_text(PINMAME_SCRIPT, encoding="utf-8")
    assert VPXParser.detect_rom(pinmame) == "afm_113b"

    original = tmp_path / "Original Table.vpx"
    original.write_bytes(b"dummy")
    (tmp_path / "Original Table.vbs").write_text(ORIGINAL_SCRIPT, encoding="utf-8")
    assert VPXParser.detect_rom(original) == ""
