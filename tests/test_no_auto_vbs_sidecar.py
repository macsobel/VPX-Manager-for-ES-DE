"""No automatic VBS sidecar on table add or replace.

Adding a table must not extract a sidecar .vbs (VPX runs the script
inside the .vpx unless a sidecar sits next to it, and an auto-extracted
sidecar can go stale or shadow the table's own script). Replacing a
table file must not extract one either, and must remove a pre-existing
sidecar only when it is provably an auto-extraction of the old table
(hash-identical to the old table's internal script). A sidecar that
differs is an override or user-edited script and is never touched.
Extraction stays available as a deliberate action in the VBS Manager
tool; these tests only cover the automatic upload flows.

Note on imports: backend modules are imported lazily inside fixtures
and tests, and the real olefile module is captured at the top of this
file. test_vpx_parser.py replaces sys.modules["olefile"] with a mock
at collection time, so importing the parser at module level here
would bind the wrong olefile into it for the whole session. The
real_parser fixture points the parser module at the real olefile for
the duration of each test here and restores it afterwards.
"""

import asyncio
import struct
import time
from pathlib import Path

import olefile as _real_olefile
import pytest

from backend.services.spike import cfb_writer

SCRIPT_A = (
    'Const cGameName = "taf_l7"\r\n'
    "Sub LoadVPM(VPMver, VBSver, VBSfile)\r\n"
    "    LoadVPinMAME\r\n"
    "End Sub\r\n"
)

SCRIPT_B = (
    'Const cGameName = "mm_109c"\r\n'
    "Sub LoadVPM(VPMver, VBSver, VBSfile)\r\n"
    "    LoadVPinMAME\r\n"
    "End Sub\r\n"
)


@pytest.fixture()
def real_parser(monkeypatch):
    """Yield (VPXParser, vbs_manager) with the parser bound to the real
    olefile module instead of the session-wide mock."""
    import backend.services.vpx_parser as vpx_parser_module
    from backend.services.vbs_manager import vbs_manager
    from backend.services.vpx_parser import VPXParser

    monkeypatch.setattr(vpx_parser_module, "olefile", _real_olefile)
    return VPXParser, vbs_manager


def _make_vpx(path: Path, script: str) -> Path:
    """Create a minimal valid .vpx whose GameData stream holds `script`
    behind the CODE marker, in the layout VPXParser reads."""
    script_bytes = script.encode("utf-8")
    gamedata = b"CODE" + struct.pack("<I", len(script_bytes)) + script_bytes
    streams = [(("GameData",), len(gamedata), lambda b=gamedata: b)]
    cfb_writer.write_cfb(path, [], streams)
    return path


# ── Hash equivalence the cleanup rule relies on ─────────────────────


def test_internal_and_sidecar_hashes_match_for_same_script(tmp_path, real_parser):
    """VPXParser.get_vbs_hash (script inside the .vpx) and
    vbs_manager.calculate_vbs_hash (sidecar file) must agree for the
    same script, whatever line endings the sidecar was stored with."""
    VPXParser, vbs_manager = real_parser
    vpx = _make_vpx(tmp_path / "Hash Table.vpx", SCRIPT_A)
    sidecar = tmp_path / "Hash Table.vbs"

    internal = VPXParser.get_vbs_hash(vpx)
    assert internal

    sidecar.write_bytes(SCRIPT_A.encode("utf-8"))
    assert vbs_manager.calculate_vbs_hash(sidecar) == internal

    # Same script stored with LF endings hashes the same (both sides
    # normalize to CRLF before hashing).
    sidecar.write_bytes(SCRIPT_A.replace("\r\n", "\n").encode("utf-8"))
    assert vbs_manager.calculate_vbs_hash(sidecar) == internal

    # A modified script is a different hash.
    sidecar.write_bytes((SCRIPT_A + "' user tweak\r\n").encode("utf-8"))
    assert vbs_manager.calculate_vbs_hash(sidecar) != internal


# ── Add table: no sidecar, ROM still detected ───────────────────────


@pytest.fixture(scope="module")
def app_client():
    from fastapi.testclient import TestClient

    import main as main_module

    return TestClient(main_module.app, raise_server_exceptions=False)


@pytest.fixture()
def add_env(tmp_path, monkeypatch, real_parser):
    """Import environment with the real parser, a spying extractor, and
    the heavy persistence steps stubbed (same pattern as the import
    fixtures in test_jobs_progress)."""
    import backend.core.database as db
    from backend.core.config import config
    from backend.services.table_file_service import TableFileService

    VPXParser, vbs_manager = real_parser

    monkeypatch.setattr(config, "tables_dir", str(tmp_path / "tables"))

    async def fake_upsert_table(data):
        return 42

    async def fake_standardize(table_id):
        return {"success": True}

    extract_calls = []

    async def spy_extract_vbs(path):
        extract_calls.append(Path(path))
        return {"success": True}

    detected = {}
    real_process = VPXParser.process_vpx_table

    def recording_process(*args, **kwargs):
        result = real_process(*args, **kwargs)
        detected["roms"] = result
        return result

    monkeypatch.setattr(db, "upsert_table", fake_upsert_table)
    monkeypatch.setattr(TableFileService, "standardize_names", fake_standardize)
    monkeypatch.setattr(vbs_manager, "extract_vbs", spy_extract_vbs)
    monkeypatch.setattr(
        VPXParser, "process_vpx_table", staticmethod(recording_process)
    )
    return {"tmp_path": tmp_path, "extract_calls": extract_calls, "detected": detected}


def _poll_job(client, job_id, timeout=15.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        resp = client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last["state"] != "running":
            return last
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} did not finish: {last}")


def test_add_table_without_vbs_creates_no_sidecar_and_detects_rom(
    app_client, add_env, tmp_path
):
    vpx_bytes = _make_vpx(tmp_path / "src.vpx", SCRIPT_A).read_bytes()

    resp = app_client.post(
        "/api/upload/import-table",
        data={
            "table_name": "Probe Table",
            "manufacturer": "Williams",
            "year": "1992",
            "auto_scrape": "false",
        },
        files={"vpx_file": ("Probe Table.vpx", vpx_bytes)},
    )
    assert resp.status_code == 202, resp.text
    final = _poll_job(app_client, resp.json()["job_id"])
    assert final["state"] == "complete", final
    assert final["result"]["success"] is True

    # The extractor was never invoked during the add.
    assert add_env["extract_calls"] == []

    # The table landed with no sidecar next to it.
    table_dirs = list((tmp_path / "tables").iterdir())
    assert len(table_dirs) == 1
    assert list(table_dirs[0].glob("*.vpx"))
    assert list(table_dirs[0].glob("*.vbs")) == []

    # ROM detection still worked from the script inside the .vpx.
    rom_versions = [
        r.get("version") if isinstance(r, dict) else r
        for r in add_env["detected"]["roms"]
    ]
    assert "taf_l7" in rom_versions


def test_add_table_with_uploaded_vbs_keeps_override(app_client, add_env, tmp_path):
    vpx_bytes = _make_vpx(tmp_path / "src.vpx", SCRIPT_A).read_bytes()
    override = "' Author-supplied VPMU override\r\n" + SCRIPT_A

    resp = app_client.post(
        "/api/upload/import-table",
        data={
            "table_name": "Override Table",
            "manufacturer": "Williams",
            "year": "1992",
            "auto_scrape": "false",
        },
        files={
            "vpx_file": ("Override Table.vpx", vpx_bytes),
            "vbs_file": ("Override Table.vbs", override.encode("utf-8")),
        },
    )
    assert resp.status_code == 202, resp.text
    final = _poll_job(app_client, resp.json()["job_id"])
    assert final["state"] == "complete", final
    assert final["result"]["success"] is True

    assert add_env["extract_calls"] == []
    table_dirs = list((tmp_path / "tables").iterdir())
    assert len(table_dirs) == 1
    sidecars = list(table_dirs[0].glob("*.vbs"))
    assert len(sidecars) == 1
    assert sidecars[0].read_bytes() == override.encode("utf-8")


# ── Replace table file: stale-extraction cleanup ────────────────────


class _FakeUpload:
    def __init__(self, filename: str, content: bytes):
        self.filename = filename
        self._content = content

    async def read(self, size: int = -1) -> bytes:
        return self._content


@pytest.fixture()
def replace_env(tmp_path, monkeypatch, real_parser):
    """A table folder holding an old .vpx, with the DB stubbed and the
    extractor spied on (same direct-call pattern as the spike upload
    tests)."""
    import backend.core.database as db
    from backend.routers import upload as upload_router

    _, vbs_manager = real_parser

    table_dir = tmp_path / "Replace Table (Williams 1992)"
    table_dir.mkdir(parents=True)
    old_vpx = _make_vpx(table_dir / "Replace Table.vpx", SCRIPT_A)

    async def fake_get_table(table_id):
        return {
            "id": table_id,
            "filename": "Replace Table.vpx",
            "folder_path": str(table_dir),
        }

    async def fake_upsert_table(data):
        return 1

    extract_calls = []

    async def spy_extract_vbs(path):
        extract_calls.append(Path(path))
        return {"success": True}

    monkeypatch.setattr(db, "get_table", fake_get_table)
    monkeypatch.setattr(db, "upsert_table", fake_upsert_table)
    monkeypatch.setattr(vbs_manager, "extract_vbs", spy_extract_vbs)

    new_bytes = _make_vpx(tmp_path / "new.vpx", SCRIPT_B).read_bytes()

    def run_replace() -> dict:
        return asyncio.run(
            upload_router.upload_file_to_table(
                table_id=1,
                request=None,
                file_type="vpx",
                file=_FakeUpload("Replace Table.vpx", new_bytes),
            )
        )

    return {
        "table_dir": table_dir,
        "vpx": old_vpx,
        "sidecar": table_dir / "Replace Table.vbs",
        "extract_calls": extract_calls,
        "run_replace": run_replace,
        "new_bytes": new_bytes,
    }


def test_replace_removes_extraction_identical_sidecar(replace_env):
    # Sidecar content is exactly the old table's internal script, as a
    # VPX auto-extraction would have written it.
    replace_env["sidecar"].write_bytes(SCRIPT_A.encode("utf-8"))

    res = replace_env["run_replace"]()
    assert res["success"] is True
    assert replace_env["extract_calls"] == []
    assert replace_env["vpx"].read_bytes() == replace_env["new_bytes"]
    assert not replace_env["sidecar"].exists()


def test_replace_preserves_differing_sidecar_byte_for_byte(replace_env):
    override = "' Author-supplied VPMU override\r\n" + SCRIPT_A
    replace_env["sidecar"].write_bytes(override.encode("utf-8"))

    res = replace_env["run_replace"]()
    assert res["success"] is True
    assert replace_env["extract_calls"] == []
    assert replace_env["vpx"].read_bytes() == replace_env["new_bytes"]
    assert replace_env["sidecar"].read_bytes() == override.encode("utf-8")


def test_replace_without_sidecar_creates_none(replace_env):
    assert not replace_env["sidecar"].exists()

    res = replace_env["run_replace"]()
    assert res["success"] is True
    assert replace_env["extract_calls"] == []
    assert replace_env["vpx"].read_bytes() == replace_env["new_bytes"]
    assert not replace_env["sidecar"].exists()
    assert list(replace_env["table_dir"].glob("*.vbs")) == []


def test_replace_keeps_sidecar_when_old_table_script_unreadable(replace_env):
    # Old table is not a readable .vpx, so no hash comparison can be
    # made; the sidecar must be left alone.
    replace_env["vpx"].write_bytes(b"not a real vpx")
    replace_env["sidecar"].write_bytes(SCRIPT_A.encode("utf-8"))

    res = replace_env["run_replace"]()
    assert res["success"] is True
    assert replace_env["sidecar"].read_bytes() == SCRIPT_A.encode("utf-8")


# ── Replace in a PuP Pack folder: sidecar regeneration ──────────────
#
# A PuP Pack setup leaves a sidecar that is the table's internal script
# plus the manager's own PuP enable edit. That sidecar differs from the
# internal script, so the stale-extraction rule above preserves it, but
# preserving it would freeze the old table's script against the
# replacement. Because the edit is small and reappliable, this one case
# is regenerated from the new table instead. Any sidecar carrying more
# than that edit is still an override and is preserved.

SCRIPT_PUP_A = (
    'Const cGameName = "taf_l7"\r\n'
    "Const UsePUP = 0\r\n"
    "Sub LoadVPM(VPMver, VBSver, VBSfile)\r\n"
    "    LoadVPinMAME\r\n"
    "End Sub\r\n"
)

SCRIPT_PUP_B = (
    'Const cGameName = "mm_109c"\r\n'
    "Const UsePUP = 0\r\n"
    "' Revised loader in the new table version\r\n"
    "Sub LoadVPM(VPMver, VBSver, VBSfile)\r\n"
    "    LoadVPinMAME\r\n"
    "End Sub\r\n"
)


@pytest.fixture()
def pup_replace_env(tmp_path, monkeypatch, real_parser):
    """A table folder holding an old .vpx whose script carries a PuP
    setting, with the DB stubbed and a realistic extractor: the fake
    extract_vbs writes the table's internal script to the sidecar path,
    like the real extraction the PuP setup relies on. Tests create the
    pupvideos directory themselves when they want a PuP Pack folder."""
    import backend.core.database as db
    from backend.routers import upload as upload_router

    VPXParser, vbs_manager = real_parser

    table_dir = tmp_path / "Replace Table (Williams 1992)"
    table_dir.mkdir(parents=True)
    old_vpx = _make_vpx(table_dir / "Replace Table.vpx", SCRIPT_PUP_A)

    async def fake_get_table(table_id):
        return {
            "id": table_id,
            "filename": "Replace Table.vpx",
            "folder_path": str(table_dir),
        }

    async def fake_upsert_table(data):
        return 1

    extract_calls = []

    async def fake_extract_vbs(path):
        path = Path(path)
        extract_calls.append(path)
        with _real_olefile.OleFileIO(str(path)) as ole:
            script_bytes = VPXParser._extract_script_from_stream(
                ole.openstream("GameData")
            )
        path.with_suffix(".vbs").write_bytes(script_bytes)
        return {"success": True}

    monkeypatch.setattr(db, "get_table", fake_get_table)
    monkeypatch.setattr(db, "upsert_table", fake_upsert_table)
    monkeypatch.setattr(vbs_manager, "extract_vbs", fake_extract_vbs)

    new_bytes = _make_vpx(tmp_path / "new.vpx", SCRIPT_PUP_B).read_bytes()

    def run_replace() -> dict:
        return asyncio.run(
            upload_router.upload_file_to_table(
                table_id=1,
                request=None,
                file_type="vpx",
                file=_FakeUpload("Replace Table.vpx", new_bytes),
            )
        )

    return {
        "table_dir": table_dir,
        "vpx": old_vpx,
        "sidecar": table_dir / "Replace Table.vbs",
        "ini": table_dir / "Replace Table.ini",
        "pupvideos": table_dir / "pupvideos",
        "extract_calls": extract_calls,
        "run_replace": run_replace,
        "new_bytes": new_bytes,
        "vbs_manager": vbs_manager,
    }


def _pup_enabled(script: str, vbs_manager) -> str:
    """The sidecar a PuP Pack setup leaves behind for `script`: the
    script itself with the manager's PuP enable edit applied."""
    enabled = vbs_manager.apply_regex_fix(script, "puppack", enable=True)
    assert vbs_manager.is_puppack_enabled(enabled)
    return enabled


def _normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "").replace("\n", "\r\n")


def test_replace_regenerates_pup_sidecar_from_new_table(pup_replace_env):
    vbs_manager = pup_replace_env["vbs_manager"]
    pup_replace_env["pupvideos"].mkdir()
    # Sidecar is exactly the old internal script plus the PuP enable
    # edit, as a PuP Pack upload would have left it.
    pup_replace_env["sidecar"].write_bytes(
        _pup_enabled(SCRIPT_PUP_A, vbs_manager).encode("utf-8")
    )

    res = pup_replace_env["run_replace"]()
    assert res["success"] is True
    assert pup_replace_env["vpx"].read_bytes() == pup_replace_env["new_bytes"]

    # The sidecar was rebuilt by extracting the NEW table's script and
    # re-enabling PuP in it; nothing of the old script remains.
    assert pup_replace_env["extract_calls"] == [pup_replace_env["vpx"]]
    sidecar_text = pup_replace_env["sidecar"].read_bytes().decode("utf-8")
    expected = _pup_enabled(SCRIPT_PUP_B, vbs_manager)
    assert _normalized(sidecar_text) == _normalized(expected)
    assert "mm_109c" in sidecar_text
    assert "taf_l7" not in sidecar_text
    assert vbs_manager.is_puppack_enabled(sidecar_text)
    # The PuP setup also ensured the table INI.
    assert "[Plugin.PUP]" in pup_replace_env["ini"].read_text(encoding="utf-8")


def test_replace_regenerates_pup_sidecar_stored_with_lf_endings(pup_replace_env):
    vbs_manager = pup_replace_env["vbs_manager"]
    pup_replace_env["pupvideos"].mkdir()
    enabled_old = _pup_enabled(SCRIPT_PUP_A, vbs_manager)
    pup_replace_env["sidecar"].write_bytes(
        enabled_old.replace("\r\n", "\n").encode("utf-8")
    )

    res = pup_replace_env["run_replace"]()
    assert res["success"] is True
    assert pup_replace_env["extract_calls"] == [pup_replace_env["vpx"]]
    sidecar_text = pup_replace_env["sidecar"].read_bytes().decode("utf-8")
    assert "mm_109c" in sidecar_text
    assert vbs_manager.is_puppack_enabled(sidecar_text)


def test_replace_preserves_pup_sidecar_with_extra_edits(pup_replace_env):
    vbs_manager = pup_replace_env["vbs_manager"]
    pup_replace_env["pupvideos"].mkdir()
    # PuP enable edit plus a further user edit: a genuine override.
    edited = _pup_enabled(SCRIPT_PUP_A, vbs_manager)
    edited += "' Operator tweak: stronger flippers\r\n"
    pup_replace_env["sidecar"].write_bytes(edited.encode("utf-8"))

    res = pup_replace_env["run_replace"]()
    assert res["success"] is True
    assert pup_replace_env["extract_calls"] == []
    assert pup_replace_env["sidecar"].read_bytes() == edited.encode("utf-8")


def test_replace_does_not_regenerate_plain_pup_extraction(pup_replace_env):
    pup_replace_env["pupvideos"].mkdir()
    # Plain extraction of the old script; PuP was never enabled in it.
    pup_replace_env["sidecar"].write_bytes(SCRIPT_PUP_A.encode("utf-8"))

    res = pup_replace_env["run_replace"]()
    assert res["success"] is True
    # Removed as a stale extraction and NOT regenerated: a replace must
    # not force-enable PuP on the new table.
    assert pup_replace_env["extract_calls"] == []
    assert not pup_replace_env["sidecar"].exists()


def test_replace_preserves_pup_enabled_sidecar_without_puppack_folder(
    pup_replace_env,
):
    vbs_manager = pup_replace_env["vbs_manager"]
    # No pupvideos directory, so this is not a PuP Pack table folder:
    # the regeneration case does not apply and the differing sidecar is
    # an override like any other (non-PuP behavior unchanged).
    enabled_old = _pup_enabled(SCRIPT_PUP_A, vbs_manager)
    pup_replace_env["sidecar"].write_bytes(enabled_old.encode("utf-8"))

    res = pup_replace_env["run_replace"]()
    assert res["success"] is True
    assert pup_replace_env["extract_calls"] == []
    assert pup_replace_env["sidecar"].read_bytes() == enabled_old.encode("utf-8")
