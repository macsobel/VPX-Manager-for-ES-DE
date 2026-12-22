"""Tests for VPMU table recognition across all machine families.

Covers _system_for_set, check_wiring (scriptless, scripted, PinMAME
collisions, and ambiguous dual-controller scripts), and table_spike_status.
"""

from pathlib import Path

import pytest

from backend.services.spike_service import (
    _required_set_from_check,
    _system_for_set,
    check_wiring,
    table_spike_status,
)


def _make_table_folder(tmp_path: Path, name: str, script_text: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "Table.vpx").write_bytes(b"not a real vpx file")
    (folder / "Table.vbs").write_text(script_text, encoding="utf-8")
    return folder


def _scriptless_vpmu(set_name: str) -> str:
    return (
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
        f'Controller.GameName = "{set_name}"\n'
        "Controller.Run\n"
    )


def _pedretti_remake(set_name: str) -> str:
    return (
        f'Const cGameName = "{set_name}"\n'
        'LoadVPMALT "", "WPC.VBS", 3.61\n'
        'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName\n'
    )


# 1. _system_for_set across all families


def test_system_for_set_covers_every_family():
    assert _system_for_set("swars_131h") == "spike2"
    assert _system_for_set("wnbjm_155") == "spike1"
    assert _system_for_set("mmr_300") == "cgc"
    assert _system_for_set("fh2_11") == "pedretti"
    assert _system_for_set("evildead_261030") == "spooky"
    assert _system_for_set("acnc_1105") == "spooky"
    assert _system_for_set("rickmorty_230322") == "spooky"
    assert _system_for_set("houdini_211025") == "american_pinball"
    assert _system_for_set("hotwheels_211024") == "american_pinball"
    assert _system_for_set("nope_999") is None
    assert _system_for_set(None) is None
    assert _system_for_set("") is None


# 2. Scriptless family recognition


def test_check_wiring_scriptless_evildead():
    result = check_wiring(_scriptless_vpmu("evildead_261030"))
    assert result["wiring"] == "wired"
    assert result["system"] == "spooky"
    assert _required_set_from_check(result) == "evildead_261030"


def test_check_wiring_scriptless_houdini():
    result = check_wiring(_scriptless_vpmu("houdini_211025"))
    assert result["wiring"] == "wired"
    assert result["system"] == "american_pinball"
    assert _required_set_from_check(result) == "houdini_211025"


def test_check_wiring_scriptless_scooby():
    result = check_wiring(_scriptless_vpmu("scooby_260930"))
    assert result["wiring"] == "wired"
    assert result["system"] == "spooky"


# 3. Scripted family recognition


def test_check_wiring_scripted_cgc():
    script = 'Const cGameName = "mmr_300"\nLoadVPMALT "", "cgc.vbs", 3.61\n'
    result = check_wiring(script)
    assert result["wiring"] == "wired"
    assert result["system"] == "cgc"
    assert _required_set_from_check(result) == "mmr_300"


def test_check_wiring_scripted_acnc():
    script = (
        'Const cGameName = "acnc_1105"\n'
        'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "wired"
    assert result["system"] == "spooky"
    assert _required_set_from_check(result) == "acnc_1105"


@pytest.mark.parametrize("set_name", ["fh2_11", "totanr_0992", "whirltc_070"])
def test_check_wiring_scripted_pedretti_remakes(set_name):
    result = check_wiring(_pedretti_remake(set_name))
    assert result["wiring"] == "wired"
    assert result["system"] == "pedretti"
    assert _required_set_from_check(result) == set_name


# 4. Collision cases: original PinMAME tables


@pytest.mark.parametrize("c_game_name", ["fh_113", "totan_14", "whirl_l3"])
def test_check_wiring_pinmame_originals_never_vpmu(c_game_name):
    script = (
        f'Const cGameName = "{c_game_name}"\n'
        'LoadVPMALT "00990300", "WPC.VBS", 3.42\n'
        'Set Controller = CreateObject("VPinMAME.Controller")\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "pinmame"
    assert result["system"] is None
    assert _required_set_from_check(result) is None


def test_check_wiring_remake_set_on_pinmame_controller_stays_pinmame():
    script = (
        'Const cGameName = "fh2_11"\n'
        'LoadVPMALT "", "WPC.VBS", 3.61\n'
        'Set Controller = CreateObject("VPinMAME.Controller")\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "pinmame"
    assert result["system"] is None
    assert _required_set_from_check(result) is None


def test_check_wiring_loadvpmalt_without_controller_is_unsupported():
    script = (
        'Const cGameName = "fh_113"\n'
        'LoadVPMALT "00990300", "WPC.VBS", 3.42\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "unsupported"
    assert result["system"] is None
    assert _required_set_from_check(result) is None


# 5. Ambiguous dual-controller script


def test_check_wiring_both_controllers_is_unsupported():
    script = (
        'Set Controller = CreateObject("VPMU.Controller")\n'
        'Set Controller = CreateObject("VPinMAME.Controller")\n'
        'Controller.GameName = "evildead_261030"\n'
    )
    result = check_wiring(script)
    assert result["wiring"] == "unsupported"
    assert result["system"] is None
    assert _required_set_from_check(result) is None


# 6. Status-level tests


def test_status_scriptless_evildead(tmp_path):
    folder = _make_table_folder(
        tmp_path, "Evil Dead", _scriptless_vpmu("evildead_261030")
    )
    status = table_spike_status(folder)
    assert status["relevant"] is True
    assert status["system"] == "spooky"
    assert status["required_set"] == "evildead_261030"
    assert status["set_info"]["family"] == "spooky"


def test_status_funhouse_original_is_not_relevant(tmp_path):
    script = (
        'Const cGameName = "fh_113"\n'
        'LoadVPMALT "00990300", "WPC.VBS", 3.42\n'
        'Set Controller = CreateObject("VPinMAME.Controller")\n'
    )
    folder = _make_table_folder(tmp_path, "FunHouse Original", script)
    status = table_spike_status(folder)
    assert status["relevant"] is False
    assert status["required_set"] is None
    assert status["system"] is None
    assert status["script"]["wiring"] == "pinmame"


def test_status_funhouse_remake_is_pedretti(tmp_path):
    folder = _make_table_folder(
        tmp_path, "FunHouse 2.0", _pedretti_remake("fh2_11")
    )
    status = table_spike_status(folder)
    assert status["relevant"] is True
    assert status["system"] == "pedretti"
    assert status["required_set"] == "fh2_11"
