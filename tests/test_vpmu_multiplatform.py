"""Tests for VPMU multi-platform support (Spike 1/2, CGC, Pedretti) and VPMU CLI."""

import json
from pathlib import Path

from backend.services import spike_service, vpmu_setup


def test_cgc_script_classified_as_wired_cgc_not_convertible():
    script = (
        'Const cGameName = "pulpf_102"\n'
        'ExecuteGlobal GetTextFile("cgc.vbs")\n'
    )
    check = spike_service.check_wiring(script)
    assert check["wiring"] == "wired"
    assert check["system"] == "cgc"
    assert check["c_game_name"] == "pulpf_102"

    expected = spike_service.expected_for_script(script)
    assert expected is not None
    assert expected["set"] == "pulpf_102"
    assert expected["system"] == "cgc"


def test_pedretti_script_classified_as_wired_pedretti_not_convertible():
    script = (
        'Const cGameName = "whirltc_070"\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
    )
    check = spike_service.check_wiring(script)
    assert check["wiring"] == "wired"
    assert check["system"] == "pedretti"
    assert check["c_game_name"] == "whirltc_070"

    expected = spike_service.expected_for_script(script)
    assert expected is not None
    assert expected["set"] == "whirltc_070"
    assert expected["system"] == "pedretti"


def test_inspect_code_and_img_files_as_vpmu_package(tmp_path):
    code_file = tmp_path / "whirlwind_070.code"
    code_file.write_bytes(b"fake-code")
    info_code = spike_service.inspect_spike_file(code_file)
    assert info_code["kind"] == "vpmu_package"
    assert info_code["system"] == "pedretti"

    img_file = tmp_path / "afmr_card.img"
    img_file.write_bytes(b"fake-img")
    info_img = spike_service.inspect_spike_file(img_file)
    assert info_img["kind"] == "vpmu_package"

    classified = spike_service.classify_game_code_file(code_file, "whirltc_070")
    assert classified["state"] == "match"
    assert classified["set"] == "whirltc_070"


def test_plugin_catalog_uses_vpmu_name_with_existing_id():
    repo = Path(__file__).resolve().parent.parent
    catalog = json.loads((repo / "backend/plugins/plugins_catalog.json").read_text())
    entry = next(p for p in catalog["plugins"] if p["id"] == "stern-spike-2")
    assert entry["name"] == "VPMU"
    assert "Chicago Gaming" in entry["description"]
    assert "Pedretti" in entry["description"]
    assert "Spike 3 is not supported" in entry["description"]


def test_find_vpmu_cli_prefers_managed_kept_copy(tmp_path):
    support = tmp_path / "support"
    cli = vpmu_setup._kept_dir(support) / "VPMU.app" / "Contents" / "MacOS" / "VPMU"
    cli.parent.mkdir(parents=True)
    cli.write_text("#!/bin/sh\nexit 0\n")
    cli.chmod(0o755)

    found = vpmu_setup.find_vpmu_cli(
        support_dir=support,
        user_dir=tmp_path / "vpx",
        app_path=None,
        os_name="Darwin",
    )
    assert found == cli
