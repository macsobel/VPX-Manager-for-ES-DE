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


def test_script_patch_spike2_table_keeps_its_set():
    text = (
        'Const cGameName = "dpool_116"\n'
        "Const swTilt = 91\n"
        'LoadVPM "", "spike2.vbs", 3.61\n'
    )
    patched = script.patch(text)
    assert patched.set == "dpool_116"
    assert "VPMUController" not in patched.script
