"""Smoke tests for the vendored vpmu-patcher (backend/services/spike/).

These exercise only the patcher's platform-independent pieces (map
loading/matching and script patching) against the vendored copy and its
real shipped maps. The upstream suite's table-writing test needs pywin32
structured storage (Windows-only) and is run separately, outside this
repo's suite. All fixtures are synthetic strings — no real tables/ROMs.
"""

import os
import sys
from pathlib import Path

import pytest

# The patcher imports itself by bare name (``from vpmu_patcher import
# ...``), exactly as spike_service.py loads it: backend/services/spike
# must be on sys.path so the package and its maps folder resolve.
SPIKE_DIR = Path(__file__).resolve().parents[1] / "backend" / "services" / "spike"
if str(SPIKE_DIR) not in sys.path:
    sys.path.insert(0, str(SPIKE_DIR))

from vpmu_patcher import convert, script  # noqa: E402


def test_map_folder_resolves_to_vendored_maps():
    folder = convert.map_folder()
    assert os.path.isdir(folder)
    names = [n for n in os.listdir(folder) if n.endswith(".json")]
    assert len(names) == 8


def test_every_shipped_map_names_its_set():
    folder = convert.map_folder()
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json"):
            continue
        m = convert.load_map(os.path.join(folder, name))
        assert convert.default_set(m), name
        assert m.get("detect"), name


def test_find_map_matches_star_wars_le():
    text = "' Star Wars LE by TreeFarmerCharlie\nSub BigTieInit\nEnd Sub\n"
    found = convert.find_map(text)
    assert found is not None
    assert found.endswith("star_wars_le.shadow.json")
    assert convert.default_set(convert.load_map(found)) == "swars_131h"


def test_find_map_returns_none_for_unrelated_script():
    assert convert.find_map("an unrelated table script") is None


def test_edit_table_part_makes_vpmu_controller():
    # VPMU 1.2.16's way: no LoadVPMALT line, no Spike2UseVPMU const; the
    # table makes the plugin's controller after controller.vbs loads and
    # after the game is named.
    head = (
        'Const cGameName = "dpool_116"\n'
        'ExecuteGlobal GetTextFile("core.vbs")\n'
        'If Err Then MsgBox "need core"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'If Err Then MsgBox "need controller"\n'
    )
    out = convert.edit_table_part(head, "dpool_116")
    call = 'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName'
    assert call in out
    assert "LoadVPMALT" not in out
    assert "Spike2UseVPMU" not in out
    assert "spike2.vbs" not in out
    lines = out.split("\n")
    assert lines.index(call) > lines.index('ExecuteGlobal GetTextFile("controller.vbs")')
    assert lines.index(call) > lines.index('Const cGameName = "dpool_116"')
    assert "' core.vbs comes with the system script" in out


def test_edit_table_part_own_loader_makes_vpmu_controller():
    # A table carrying its own loader subs: the controller is made where
    # core.vbs loaded, and its bare LoadVPinMAME call becomes the same line.
    head = (
        'Const cGameName = "dpool_116"\n'
        "Sub LoadVPMALT\n"
        "End Sub\n"
        "Sub LoadVPinMAME\n"
        "End Sub\n"
        'ExecuteGlobal GetTextFile("core.vbs")\n'
        "LoadVPinMAME\n"
    )
    out = convert.edit_table_part(head, "dpool_116")
    call = 'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName'
    assert out.count(call) == 2
    assert "spike2.vbs" not in out
    assert "Sub PadOldLoadVPinMAME" in out


def test_script_patch_spike2_table_keeps_its_set():
    text = (
        'Const cGameName = "dpool_116"\n'
        "Const swTilt = 91\n"
        'LoadVPM "", "spike2.vbs", 3.61\n'
    )
    patched = script.patch(text)
    assert patched.set == "dpool_116"
    assert "VPMUController" not in patched.script


CALL = 'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName'


def test_script_patch_spike2_makes_vpmu_controller():
    # VPMU 1.2.16's way, mirroring convert.py: the spike2.vbs load line is
    # replaced by making the plugin's controller; no LoadVPMALT is emitted.
    text = (
        'Const cGameName = "dpool_116"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "", "spike2.vbs", 3.61\n'
    )
    patched = script.patch(text)
    assert CALL in patched.script
    assert "LoadVPMALT" not in patched.script
    assert "LoadVPM " not in patched.script
    assert "Spike2UseVPMU" not in patched.script
    assert patched.script.count('CreateObject("VPMU.Controller")') == 1


def test_script_patch_upgrades_old_form_spike2():
    # A table patched by an earlier version (the LoadVPMALT form) upgrades
    # cleanly: the load line becomes the controller line, once.
    text = (
        'Const cGameName = "dpool_116"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPMALT "", "spike2.vbs", 3.61\n'
    )
    patched = script.patch(text)
    assert CALL in patched.script
    assert "LoadVPMALT" not in patched.script
    assert patched.script.count('CreateObject("VPMU.Controller")') == 1


def test_script_patch_names_game_before_making_controller():
    # cGameName assigned after the load line: the controller is made where
    # the game is named, not where the load was.
    text = (
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "", "spike2.vbs", 3.61\n'
        'Const cGameName = "dpool_116"\n'
    )
    patched = script.patch(text)
    lines = patched.script.split("\n")
    assert lines.index(CALL) > lines.index('Const cGameName = "dpool_116"')
    assert "LoadVPMALT" not in patched.script


def test_script_patch_cgc_keeps_tables_own_controller_creation():
    # A CGC table that makes PinMAME's controller itself: the load is
    # dropped, its own creation is pointed at VPMU, and no second creation
    # (and no LoadVPinMAME override) is added.
    text = (
        'Const cGameName = "pulpf_102"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "01000000", "cgc.vbs", 3.61\n'
        'Set Controller = CreateObject("VPinMAME.Controller")\n'
    )
    patched = script.patch(text)
    assert patched.set == "pulpf_102"
    assert "LoadVPMALT" not in patched.script
    assert patched.script.count('CreateObject("VPMU.Controller")') == 1
    assert "VPMUController" not in patched.script
    assert "LoadVPinMAME" not in patched.script


def test_script_patch_upgrades_old_form_cgc_without_double_creation():
    # An earlier patcher's CGC output: LoadVPMALT load, a VPMU creation of
    # the table's own, and the LoadVPinMAME override. Re-patching drops
    # the load and adds no second controller creation.
    text = (
        'Const cGameName = "pulpf_102"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        "' vpmu-patcher: VPMU setup\n"
        'ExecuteGlobal "Sub LoadVPinMAME(VPMver, VBSfile, VBSver)" & vbNewLine & _\n'
        '    "Err.Clear : Set Controller = VPMUController()" & vbNewLine & _\n'
        '    "End Sub"\n'
        'LoadVPMALT "", "cgc.vbs", 3.61\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
        'Function VPMUController() : Set VPMUController = CreateObject("VPMU.Controller") : End Function\n'
    )
    patched = script.patch(text)
    assert "LoadVPMALT" not in patched.script
    assert patched.script.count('Set Controller = CreateObject("VPMU.Controller")') == 1


def test_script_patch_wpc_remake_makes_vpmu_controller():
    text = (
        'Const cGameName = "mm_109c"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "01000000", "wpc.vbs", 3.61\n'
    )
    patched = script.patch(text)
    assert patched.set == "mmr_300"
    assert CALL in patched.script
    assert "LoadVPMALT" not in patched.script
    assert "VPMUController" not in patched.script


def test_script_patch_refuses_already_converted_script():
    text = (
        'Const cGameName = "tmnt_159"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        + CALL + "\n"
    )
    with pytest.raises(script.Refused, match="already runs VPMU"):
        script.patch(text)


def test_script_patch_s11_whirlwind_with_own_controller_creation():
    text = (
        'Const cGameName = "whirl_l3"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "01000000", "S11.VBS", 3.61\n'
        'Set Controller = CreateObject("VPinMAME.Controller")\n'
    )
    patched = script.patch(text)
    assert patched.set == "whirltc_070"
    assert 'Const cGameName = "whirltc_070"' in patched.script
    assert patched.script.count('CreateObject("VPMU.Controller")') == 1
    assert "LoadVPMALT" not in patched.script


def test_script_patch_s11_whirlwind_makes_vpmu_controller():
    text = (
        'Const cGameName = "whirl_l3"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "01000000", "S11.VBS", 3.61\n'
    )
    patched = script.patch(text)
    assert patched.set == "whirltc_070"
    assert CALL in patched.script
    assert patched.script.count('CreateObject("VPMU.Controller")') == 1
    assert "LoadVPMALT" not in patched.script


def test_script_patch_wpc_totan_remake():
    text = (
        'Const cGameName = "totan_14"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "01000000", "wpc.vbs", 3.61\n'
    )
    patched = script.patch(text)
    assert patched.set == "totanr_0992"
    assert 'Const cGameName = "totanr_0992"' in patched.script
    assert CALL in patched.script


def test_script_patch_refuses_unmapped_s11_set():
    text = (
        'Const cGameName = "f14_l1"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "01000000", "S11.VBS", 3.61\n'
    )
    with pytest.raises(script.Refused, match="Whirlwind"):
        script.patch(text)


def test_script_patch_refuses_unmapped_wpc_set():
    text = (
        'Const cGameName = "taf_l7"\n'
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'LoadVPM "01000000", "wpc.vbs", 3.61\n'
    )
    with pytest.raises(script.Refused, match="Tales of the Arabian Nights"):
        script.patch(text)


def test_script_patch_refuses_scriptless_spooky_table():
    text = (
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
        'Controller.GameName = "evildead_261030"\n'
        "Controller.Run\n"
    )
    with pytest.raises(script.Refused, match="already runs VPMU 1.2.16's way"):
        script.patch(text)


def test_script_patch_refuses_scriptless_american_pinball_table():
    text = (
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
        'Controller.GameName = "houdini_211025"\n'
        "Controller.Run\n"
    )
    with pytest.raises(script.Refused, match="already runs VPMU 1.2.16's way"):
        script.patch(text)


def test_script_patch_refuses_scriptless_vpinmame_table():
    text = (
        'ExecuteGlobal GetTextFile("controller.vbs")\n'
        'Set Controller = CreateObject("VPinMAME.Controller")\n'
        'Controller.GameName = "taf_l7"\n'
        "Controller.Run\n"
    )
    with pytest.raises(script.Refused, match="loads no PinMAME system script"):
        script.patch(text)
