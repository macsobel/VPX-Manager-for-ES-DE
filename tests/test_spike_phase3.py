"""Phase 3 integration and contract tests for multi-family VPMU support.

Covers:
- set_builder.set_entry metadata lookup across families
- set_builder.identify_source fallback for Chicago Gaming and Pedretti images
- spike_service table_spike_status set_info and expected_for_script fields
- run_spike_pipeline end-to-end key and parts_consent flow for P-ROC .pkg sets
- Key non-persistence across pipeline results, disk outputs, and log records
- /api/tools/spike/build endpoint threading of key and parts_consent
- Frontend source contracts for tables.js and upload.js
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import types
from pathlib import Path

import pytest

import backend.routers.tools as tools_router
import backend.services
from backend.services import spike_service
from backend.services.spike import (
    family_recipes,
    pkg,
    set_builder,
    sets_db,
)
from tests.test_spike_family_builder import (
    TEST_KEY_STR,
    _build_zip_bytes,
    _encrypt_pkg,
    _make_fake_linux_kit,
    _proc_fixture,
)
from tests.test_spike_family_images import (
    Ext2Writer,
    _mbr_image,
    _pulpf_attempt,
    _pulpf_db,
    _totan_db,
    _totan_fixture_files,
)
from tests.test_spike_pipeline import WIRED_SWARS, make_table

REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_PAGES = REPO_ROOT / "frontend" / "pages"

WIRED_ACNC = (
    'Const cGameName = "acnc_1105"\n'
    'Set Controller = CreateObject("VPMU.Controller")\n'
)

WIRED_HOUDINI = (
    'Const cGameName = "houdini_211025"\n'
    'Set Controller = CreateObject("VPMU.Controller")\n'
)


def _fake_vpmu_setup(ready=True, message=""):
    module = types.ModuleType("backend.services.vpmu_setup")
    module.find_vpmu_cli = lambda *args, **kwargs: None
    module.build_rom_set_with_vpmu_cli = lambda *args, **kwargs: {
        "success": False,
        "error": "VPMU is not installed.",
    }
    module.check_readiness = lambda repair=False: {
        "ready": ready,
        "missing": [] if ready else ["plugin"],
        "message": message,
        "ini_pending": False,
        "enabled": ready,
        "plugin_present": ready,
        "scripts": [],
        "vpx_version_ok": True,
        "user_dir": "/tmp/fake-user",
        "ini_path": "/tmp/fake-user/VPinballX.ini",
    }
    return module


@pytest.fixture
def fake_readiness(monkeypatch):
    """Inject a ready vpmu_setup stub so pipeline tests are deterministic."""

    def install(ready=True, message=""):
        module = _fake_vpmu_setup(ready=ready, message=message)
        monkeypatch.setitem(sys.modules, "backend.services.vpmu_setup", module)
        monkeypatch.setattr(backend.services, "vpmu_setup", module, raising=False)
        return module

    install(ready=True)
    return install


def _merged_db_with_proc(fixture_db):
    """Merge the fixture PROC_SETS onto the real sets database lists."""
    real_db = sets_db.load_database()
    return types.SimpleNamespace(
        SPIKE2_ROOT=real_db.SPIKE2_ROOT,
        SPIKE2_SETS=real_db.SPIKE2_SETS,
        SPIKE1_SETS=real_db.SPIKE1_SETS,
        CGC_SETS=real_db.CGC_SETS,
        CGC_ROMS=real_db.CGC_ROMS,
        PEDRETTI_SETS=real_db.PEDRETTI_SETS,
        FH2_ROMS=real_db.FH2_ROMS,
        WW_ROMS=real_db.WW_ROMS,
        TOTAN_FILES=real_db.TOTAN_FILES,
        SPOOKY_SETS=real_db.SPOOKY_SETS,
        PROC_SETS=fixture_db.PROC_SETS,
    )


def _setup_acnc_pipeline_env(tmp_path: Path, monkeypatch):
    """Prepare a synthetic ACNC table folder, encrypted .pkg, and fake Linux kit."""
    fixture_db, members = _proc_fixture()
    merged_db = _merged_db_with_proc(fixture_db)
    kit_rows, artifacts = _make_fake_linux_kit()
    by_url = {row["url"]: artifacts[row["file"]] for row in kit_rows}

    monkeypatch.setattr(sets_db, "load_database", lambda *a, **kw: merged_db)
    monkeypatch.setattr(family_recipes, "PYTHON27_KIT_LINUX", kit_rows)

    def fake_fetcher(url, dest_path, size):
        Path(dest_path).write_bytes(by_url[url])

    table = make_table(tmp_path, WIRED_ACNC, name="Alice Cooper (Spooky 2018)")
    pkg_path = table / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    return table, pkg_path, fake_fetcher


# -- A) set_builder.set_entry ----------------------------------------------


def test_set_entry_across_families():
    acnc = set_builder.set_entry("acnc_1105")
    assert acnc is not None
    assert acnc["family"] == "spooky"
    assert acnc["key_required"] is True
    assert acnc["input_kind"] == "pkg"

    houdini = set_builder.set_entry("houdini_211025")
    assert houdini is not None
    assert houdini["family"] == "american_pinball"
    assert houdini["key_required"] is True
    assert houdini["input_kind"] == "pkg"

    pulpf = set_builder.set_entry("pulpf_102")
    assert pulpf is not None
    assert pulpf["family"] == "cgc"
    assert pulpf["key_required"] is False

    swars = set_builder.set_entry("swars_131")
    assert swars is not None
    assert swars["family"] == "spike2"
    assert swars["key_required"] is False

    assert set_builder.set_entry("unknown_nonexistent_set_999") is None
    assert set_builder.set_entry("") is None
    assert set_builder.set_entry(None) is None


# -- B) identify_source on family card images ------------------------------


def test_identify_source_cgc_pulpf_image(tmp_path: Path, monkeypatch):
    prog102 = b"pulpf-102-bin" * 10
    prog104 = b"pulpf-104-binary-longer" * 10
    shared_lib = b"shared-lib-bytes" * 8
    only102 = b"only-102-lib" * 5

    monkeypatch.setattr(family_recipes, "CGC_ATTEMPTS", [_pulpf_attempt()])
    db = _pulpf_db(prog102, prog104, shared_lib, only102)

    fs = Ext2Writer()
    fs.add_file("/home/ubuntu/pin/pin", prog102)
    fs.add_file("/lib/libfoo.so", shared_lib)
    fs.add_file("/lib/libold102.so", only102)

    img_path = tmp_path / "pulpf.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    res = set_builder.identify_source(img_path, db=db)
    assert res["system"] == "cgc"
    assert res["matched_set"] == "pulpf_102"


def test_identify_source_pedretti_totan_image(tmp_path: Path):
    files_map = _totan_fixture_files()
    db = _totan_db(files_map)

    fs = Ext2Writer()
    for path, data in files_map.items():
        fs.add_file(path, data)

    img_path = tmp_path / "totan.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    res = set_builder.identify_source(img_path, db=db)
    assert res["system"] == "pedretti"
    assert res["matched_set"] == "totanr_0992"


def test_identify_source_random_img_not_cgc_or_pedretti(tmp_path: Path):
    img_path = tmp_path / "random.img"
    img_path.write_bytes(bytes((i * 37 + 13) % 256 for i in range(4096)))

    res = set_builder.identify_source(img_path)
    assert res["matched_set"] is None
    assert res["system"] not in ("cgc", "pedretti")


# -- C) Status and expected fields -----------------------------------------


def test_table_spike_status_and_expected_for_key_required_sets(
    tmp_path: Path, fake_readiness
):
    acnc_folder = make_table(tmp_path, WIRED_ACNC, name="ACNC (Spooky 2018)")
    status = spike_service.table_spike_status(acnc_folder)
    assert status["set_info"] is not None
    assert status["set_info"]["key_required"] is True
    assert status["set_info"]["family"] == "spooky"
    if sys.platform.startswith("linux"):
        assert status["set_info"]["playable_here"] is False

    expected_acnc = spike_service.expected_for_script(WIRED_ACNC)
    assert expected_acnc is not None
    assert expected_acnc["key_required"] is True
    assert expected_acnc["family"] == "spooky"

    houdini_folder = make_table(
        tmp_path, WIRED_HOUDINI, name="Houdini (American Pinball 2017)"
    )
    houdini_status = spike_service.table_spike_status(houdini_folder)
    assert houdini_status["set_info"] is not None
    assert houdini_status["set_info"]["key_required"] is True
    assert houdini_status["set_info"]["family"] == "american_pinball"
    if sys.platform.startswith("linux"):
        assert houdini_status["set_info"]["playable_here"] is False

    expected_houdini = spike_service.expected_for_script(WIRED_HOUDINI)
    assert expected_houdini is not None
    assert expected_houdini["key_required"] is True
    assert expected_houdini["family"] == "american_pinball"


def test_table_spike_status_spike2_set_info_not_key_required(
    tmp_path: Path, fake_readiness
):
    swars_folder = make_table(tmp_path, WIRED_SWARS, name="Star Wars (Stern 2017)")
    status = spike_service.table_spike_status(swars_folder)
    assert status["set_info"] is not None
    assert status["set_info"]["key_required"] is False
    assert status["set_info"]["family"] == "spike2"


# -- D) Pipeline key and parts flow ----------------------------------------


def test_pipeline_pkg_without_key_reports_key_error(
    tmp_path: Path, monkeypatch, fake_readiness
):
    table, _pkg_path, fake_fetcher = _setup_acnc_pipeline_env(
        tmp_path, monkeypatch
    )

    res = spike_service.run_spike_pipeline(table, fetcher=fake_fetcher)
    assert res["success"] is False
    assert "key" in (res["error"] or "").lower()
    assert not (table / "pinmame" / "roms" / "acnc_1105.zip").exists()


def test_pipeline_pkg_with_key_no_parts_consent_prompts_for_parts(
    tmp_path: Path, monkeypatch, fake_readiness
):
    table, _pkg_path, fake_fetcher = _setup_acnc_pipeline_env(
        tmp_path, monkeypatch
    )

    res = spike_service.run_spike_pipeline(
        table, key=TEST_KEY_STR, parts_consent=False, fetcher=fake_fetcher
    )
    assert res["success"] is False
    assert res["parts_needed"]
    assert isinstance(res["parts_needed"], list)
    assert res["parts_needed"][0].get("files")
    assert not (table / "pinmame" / "roms" / "acnc_1105.zip").exists()


def test_pipeline_pkg_with_key_and_parts_consent_builds_set(
    tmp_path: Path, monkeypatch, fake_readiness
):
    table, _pkg_path, fake_fetcher = _setup_acnc_pipeline_env(
        tmp_path, monkeypatch
    )

    res = spike_service.run_spike_pipeline(
        table, key=TEST_KEY_STR, parts_consent=True, fetcher=fake_fetcher
    )
    assert res["success"] is True, res
    assert (table / "pinmame" / "roms" / "acnc_1105.zip").is_file()


# -- E) Key non-persistence ------------------------------------------------


def test_pipeline_key_never_persisted_in_result_disk_or_logs(
    tmp_path: Path, monkeypatch, fake_readiness, caplog
):
    table, pkg_path, fake_fetcher = _setup_acnc_pipeline_env(
        tmp_path, monkeypatch
    )

    with caplog.at_level(logging.DEBUG):
        res = spike_service.run_spike_pipeline(
            table, key=TEST_KEY_STR, parts_consent=True, fetcher=fake_fetcher
        )

    assert res["success"] is True, res
    assert (table / "pinmame" / "roms" / "acnc_1105.zip").is_file()

    serialized = json.dumps(res, default=str)
    assert TEST_KEY_STR not in serialized

    key_bytes = TEST_KEY_STR.encode("utf-8")
    resolved_pkg = pkg_path.resolve()
    for path in table.rglob("*"):
        if not path.is_file():
            continue
        if path.resolve() == resolved_pkg:
            continue
        assert key_bytes not in path.read_bytes(), f"key leaked into {path}"

    for record in caplog.records:
        assert TEST_KEY_STR not in record.getMessage()
        assert TEST_KEY_STR not in str(record.msg)
        assert TEST_KEY_STR not in str(record.args)


# -- F) Build endpoint threading -------------------------------------------


def test_build_endpoint_threads_key_and_parts_consent(
    tmp_path: Path, monkeypatch
):
    recorded = {}

    def fake_pipeline(folder, **kwargs):
        recorded["folder"] = folder
        recorded["kwargs"] = kwargs
        return {"ran": True, "success": True, "error": ""}

    async def fake_table_folder(table_id):
        recorded["table_id"] = table_id
        return tmp_path

    monkeypatch.setattr(tools_router, "run_spike_pipeline", fake_pipeline)
    monkeypatch.setattr(tools_router, "_spike_table_folder", fake_table_folder)

    req = tools_router.SpikeBuildRequest(
        table_id=1, key="k", parts_consent=True
    )
    res = asyncio.run(tools_router.build_spike_table(req))

    assert res["success"] is True
    assert recorded["table_id"] == 1
    assert recorded["folder"] == tmp_path
    assert recorded["kwargs"]["key"] == "k"
    assert recorded["kwargs"]["parts_consent"] is True


# -- G) Frontend source tests ----------------------------------------------


def test_tables_js_key_parts_and_play_later_contract():
    text = (FRONTEND_PAGES / "tables.js").read_text(encoding="utf-8")

    assert "spike-key-input" in text
    assert "key_required" in text
    key_guard_pos = text.index("key_required")
    key_input_pos = text.index("spike-key-input")
    assert key_guard_pos < key_input_pos

    assert "will play when VPMU support for this platform ships" in text
    assert "Download build parts?" in text
    assert "parts_consent" in text
    # parts_needed is a list of part dicts at the pipeline level.
    assert "Array.isArray(data.parts_needed" in text


def test_upload_js_key_accept_and_play_later_contract():
    text = (FRONTEND_PAGES / "upload.js").read_text(encoding="utf-8")

    assert "rom-spike-key" in text
    assert "append('spike_key'" in text
    assert "will play when VPMU support for this platform ships" in text
    assert "Array.isArray(spikePipeline.parts_needed" in text

    rom_slot_lines = [
        line for line in text.splitlines() if "_renderFileSlot('rom'" in line
    ]
    assert rom_slot_lines
    assert any(".pkg" in line and ".ed" in line for line in rom_slot_lines)


def test_frontend_never_writes_key_to_web_storage():
    for filename in ("tables.js", "upload.js"):
        text = (FRONTEND_PAGES / filename).read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            has_storage = "localStorage" in line or "sessionStorage" in line
            has_key = "spike-key" in line or "spike_key" in line
            assert not (has_storage and has_key), (
                f"{filename}:{lineno} touches storage with spike key: {line}"
            )


def test_tables_js_video_key_field_contract():
    tables_text = (FRONTEND_PAGES / "tables.js").read_text(encoding="utf-8")
    upload_text = (FRONTEND_PAGES / "upload.js").read_text(encoding="utf-8")

    assert "spike-video-key-input" in tables_text
    assert "/api/tools/spike/video-key" in tables_text
    assert "video_key_file" in tables_text
    assert "This set also needs its video key:" in tables_text
    assert "holds no video key" in tables_text

    key_format_sentence = (
        "the key is 32 characters, or the same key as 64 hex digits"
    )
    assert key_format_sentence in tables_text
    assert key_format_sentence in upload_text


def test_frontend_openpgp_passphrase_hint_contract():
    aes_hint = (
        "This set's game software is encrypted. Type or paste its key: "
        "the key is 32 characters, or the same key as 64 hex digits (0-9, a-f). "
        "It is used for this build only and is never saved."
    )
    passphrase_hint = (
        "This set's game software is encrypted. Type or paste its passphrase: "
        "it is typed as it is, every letter, digit and sign counts, and capitals too. "
        "It is used for this build only and is never saved."
    )
    for filename in ("tables.js", "upload.js"):
        text = (FRONTEND_PAGES / filename).read_text(encoding="utf-8")
        assert "family === 'spooky'" in text
        assert "input_kind === 'pkg'" in text
        assert "Game software key" in text
        assert "Game software passphrase" in text
        assert "Type or paste the key for this set's game software" in text
        assert "Type or paste the passphrase for this set's game software" in text
        assert aes_hint in text
        assert passphrase_hint in text

    # WWE / Spike 1 video key hint in tables.js remains untouched.
    tables_text = (FRONTEND_PAGES / "tables.js").read_text(encoding="utf-8")
    assert "The game's LCD videos need this key, which is not in the set." in tables_text

    # Upload flow's spike_expected payload carries input_kind alongside family.
    exp = spike_service.expected_for_script(
        'Const cGameName = "halloween_119"\n'
        'Set Controller = CreateObject("VPMU.Controller")\n'
    )
    assert exp is not None
    assert exp["family"] == "spooky"
    assert exp["input_kind"] == "pkg"
    assert exp["key_required"] is True


def test_tools_js_sets_waiting_note_contract():
    text = (FRONTEND_PAGES / "tools.js").read_text(encoding="utf-8")

    assert "waiting_sets" in text
    assert "needs a newer VPX Manager" in text
    assert "need a newer VPX Manager" in text
    assert "will appear once VPX Manager is updated" in text
    assert text.index("waiting_sets") < text.index("needs a newer VPX Manager")
    assert "Show the" in text
