"""Tests for the DMD Colorization Converter service
(backend/services/colorization_service.py).

PAC fixtures are real PAC files built with the vendored pac2vni's own
test packer and its DUMMY key (as in test_pac_service.py). Serum
conversions are stubbed at the serum_service boundary — the native
helper itself is covered by test_serum_service.py and by the manual
libserum proof in the build notes.
"""

import importlib.util
import zipfile
from pathlib import Path

import pytest

from backend.services import colorization_service, serum_service

DUMMY_KEY_HEX = "00112233445566778899aabbccddeeff"
DUMMY_KEY = bytes.fromhex(DUMMY_KEY_HEX)

FAKE_PAL = bytes([2]) + bytes((i * 7) % 256 for i in range(300))
FAKE_ANIM = b"VPIN" + bytes((i * 13) % 256 for i in range(500))
FAKE_CROMC = b"CROM" + b"\x09\x00" + b"fake-concentrate"


def _load_pac2vni():
    script = (
        Path(__file__).resolve().parents[1]
        / "backend"
        / "services"
        / "pac"
        / "pac2vni.py"
    )
    spec = importlib.util.spec_from_file_location("pac2vni_vendored", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pac2vni = _load_pac2vni()


def make_pac(path: Path, key: bytes = DUMMY_KEY) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pac2vni._make_test_pac(2, key, FAKE_PAL, FAKE_ANIM))
    return path


def rom_dir(tables: Path, table: str, rom: str) -> Path:
    d = tables / table / "pinmame" / "altcolor" / rom
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def tables_dir(tmp_path):
    return tmp_path / "vpinball"


@pytest.fixture(autouse=True)
def vpx_not_running(monkeypatch):
    monkeypatch.setattr(colorization_service, "vpx_running", lambda: False)


@pytest.fixture
def fake_serum(monkeypatch):
    """Stub serum conversions; records calls, fails for 'bad' stems."""
    calls = []

    def fake_convert(crz_path, out_path, support_dir=None, opener=None):
        calls.append(Path(crz_path))
        if "bad" in Path(crz_path).stem:
            return False, "libserum could not load the colorization."
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(FAKE_CROMC)
        return True, ""

    monkeypatch.setattr(serum_service, "convert_crz", fake_convert)
    return calls


# ── Combined scan: counterpart rules ────────────────────────────────


def test_scan_finds_crz_without_cromc(tables_dir):
    d = rom_dir(tables_dir, "Medieval Madness (Williams 1997)", "mm_109c")
    (d / "mm_109c.cRZ").write_bytes(b"serum")

    rows = colorization_service.scan_colorizations(tables_dir)
    assert len(rows) == 1
    assert rows[0]["kind"] == "serum"
    assert rows[0]["rom"] == "mm_109c"
    assert rows[0]["filename"] == "mm_109c.cRZ"


def test_scan_finds_uppercase_crz(tables_dir):
    d = rom_dir(tables_dir, "Attack from Mars (Bally 1995)", "afm_113b")
    (d / "afm_113b.CRZ").write_bytes(b"serum")

    rows = colorization_service.scan_colorizations(tables_dir)
    assert [r["kind"] for r in rows] == ["serum"]


def test_scan_skips_crz_with_cromc(tables_dir):
    d = rom_dir(tables_dir, "Medieval Madness (Williams 1997)", "mm_109c")
    (d / "mm_109c.cRZ").write_bytes(b"serum")
    (d / "mm_109c.cROMc").write_bytes(FAKE_CROMC)

    assert colorization_service.scan_colorizations(tables_dir) == []


def test_scan_pac_counterpart_is_any_pal(tables_dir):
    d = rom_dir(tables_dir, "Table A (Bally 1990)", "roma_10")
    make_pac(d / "roma_10.pac")

    rows = colorization_service.scan_colorizations(tables_dir)
    assert [r["kind"] for r in rows] == ["pac"]

    # Any .pal in the folder — not just pin2dmd.pal — counts.
    (d / "roma_10.pal").write_bytes(FAKE_PAL)
    assert colorization_service.scan_colorizations(tables_dir) == []


def test_scan_finds_zipped_crz(tables_dir):
    d = rom_dir(tables_dir, "Table C (Sega 1992)", "romc_30")
    with zipfile.ZipFile(d / "color pack.zip", "w") as zf:
        zf.writestr("inner/romc_30.cRZ", b"serum")
        zf.writestr("readme.txt", "ignore me")

    rows = colorization_service.scan_colorizations(tables_dir)
    assert len(rows) == 1
    assert rows[0]["kind"] == "serum"
    assert rows[0]["zipped"] is True
    assert rows[0]["member"] == "inner/romc_30.cRZ"
    assert rows[0]["filename"] == "romc_30.cRZ"


def test_scan_finds_both_kinds_in_one_folder(tables_dir):
    d = rom_dir(tables_dir, "Table A (Bally 1990)", "roma_10")
    make_pac(d / "roma_10.pac")
    (d / "roma_10.cRZ").write_bytes(b"serum")

    kinds = sorted(
        r["kind"] for r in colorization_service.scan_colorizations(tables_dir)
    )
    assert kinds == ["pac", "serum"]


# ── Batch conversion ────────────────────────────────────────────────


def test_convert_all_mixed_batch_with_failure(tables_dir, fake_serum):
    good_pac = rom_dir(tables_dir, "Good PAC (Bally 1990)", "good_10")
    make_pac(good_pac / "good_10.pac")
    good_crz = rom_dir(tables_dir, "Good Serum (Bally 1990)", "nice_10")
    (good_crz / "nice_10.cRZ").write_bytes(b"serum")
    bad_crz = rom_dir(tables_dir, "Bad Serum (Bally 1990)", "bad_10")
    (bad_crz / "bad_10.cRZ").write_bytes(b"serum")

    rows = colorization_service.scan_colorizations(tables_dir)
    ids = [r["id"] for r in rows]
    results = colorization_service.convert_colorizations(
        tables_dir, DUMMY_KEY_HEX, ids
    )
    by_id = {r["id"]: r for r in results}
    assert [r["id"] for r in results] == ids  # request order preserved

    pac_row = next(r for r in rows if r["kind"] == "pac")
    nice_row = next(r for r in rows if r["rom"] == "nice_10")
    bad_row = next(r for r in rows if r["rom"] == "bad_10")
    assert by_id[pac_row["id"]]["success"] is True
    assert by_id[nice_row["id"]]["success"] is True
    assert by_id[bad_row["id"]]["success"] is False
    assert by_id[bad_row["id"]]["error"]

    assert (good_pac / "pin2dmd.pal").read_bytes() == FAKE_PAL
    assert (good_pac / "pin2dmd.vni").read_bytes() == FAKE_ANIM
    assert (good_crz / "nice_10.cROMc").read_bytes() == FAKE_CROMC
    # The converted rows drop out of a fresh scan; the failure remains.
    remaining = colorization_service.scan_colorizations(tables_dir)
    assert [r["rom"] for r in remaining] == ["bad_10"]


def test_convert_batch_key_missing_only_blocks_pac(tables_dir, fake_serum):
    pac_d = rom_dir(tables_dir, "PAC Table (Bally 1990)", "roma_10")
    make_pac(pac_d / "roma_10.pac")
    crz_d = rom_dir(tables_dir, "Serum Table (Bally 1990)", "romb_20")
    (crz_d / "romb_20.cRZ").write_bytes(b"serum")

    rows = colorization_service.scan_colorizations(tables_dir)
    results = colorization_service.convert_colorizations(
        tables_dir, "", [r["id"] for r in rows]
    )
    by_kind = {r["kind"]: r for r in results}
    assert by_kind["pac"]["success"] is False
    assert by_kind["pac"]["needs_key"] is True
    assert "PAC key" in by_kind["pac"]["error"]
    assert by_kind["serum"]["success"] is True


def test_convert_batch_refused_while_vpx_running(tables_dir, monkeypatch, fake_serum):
    d = rom_dir(tables_dir, "Table A (Bally 1990)", "roma_10")
    make_pac(d / "roma_10.pac")
    monkeypatch.setattr(colorization_service, "vpx_running", lambda: True)

    rows = colorization_service.scan_colorizations(tables_dir)
    results = colorization_service.convert_colorizations(
        tables_dir, DUMMY_KEY_HEX, [rows[0]["id"]]
    )
    assert results[0]["success"] is False
    assert "running" in results[0]["error"].lower()
    assert not (d / "pin2dmd.pal").exists()


def test_convert_batch_row_refused_while_table_lock_held(tables_dir, fake_serum):
    # Mega-pass cross-system fix: conversions take the shared
    # per-table write lock (the JobStore registry, folder key). A
    # table with a writer already running fails just its own row
    # with the "already running" error; once free, it converts.
    from backend.services.job_store import job_store

    d = rom_dir(tables_dir, "Busy Table (Bally 1990)", "busy_10")
    make_pac(d / "busy_10.pac")
    rows = colorization_service.scan_colorizations(tables_dir)
    key = "folder:Busy Table (Bally 1990)"

    assert job_store.acquire_table_lock(key, "test:other-writer")
    try:
        results = colorization_service.convert_colorizations(
            tables_dir, DUMMY_KEY_HEX, [rows[0]["id"]]
        )
        assert results[0]["success"] is False
        assert "already running" in results[0]["error"]
        assert not (d / "pin2dmd.pal").exists()
    finally:
        job_store.release_table_lock(key, "test:other-writer")

    results = colorization_service.convert_colorizations(
        tables_dir, DUMMY_KEY_HEX, [rows[0]["id"]]
    )
    assert results[0]["success"] is True
    assert (d / "pin2dmd.pal").read_bytes() == FAKE_PAL


def test_convert_zipped_crz(tables_dir, fake_serum):
    d = rom_dir(tables_dir, "Table C (Sega 1992)", "romc_30")
    with zipfile.ZipFile(d / "pack.zip", "w") as zf:
        zf.writestr("romc_30.cRZ", b"serum")

    rows = colorization_service.scan_colorizations(tables_dir)
    results = colorization_service.convert_colorizations(
        tables_dir, DUMMY_KEY_HEX, [rows[0]["id"]]
    )
    assert results[0]["success"] is True
    assert (d / "romc_30.cROMc").read_bytes() == FAKE_CROMC


# ── Table list + suggestion ─────────────────────────────────────────


def _fake_tables():
    return [
        {
            "id": 1,
            "display_name": "Attack from Mars (Bally 1995)",
            "folder_path": "/tables/Attack from Mars (Bally 1995)",
            "filename": "afm.vpx",
            "vps_id": "",
        },
        {
            "id": 2,
            "display_name": "Medieval Madness (Williams 1997)",
            "folder_path": "/tables/Medieval Madness (Williams 1997)",
            "filename": "mm.vpx",
            "vps_id": "",
        },
        {
            "id": 3,
            "display_name": "Unknown Table",
            "folder_path": "/tables/Unknown Table",
            "filename": "unknown.vpx",
            "vps_id": "",
        },
    ]


def _detector(path, vps_id=None):
    return {"afm.vpx": "afm_113b", "mm.vpx": "mm_109c"}.get(Path(path).name)


def test_list_tables_skips_undetectable():
    items = colorization_service.list_tables(_fake_tables(), rom_detector=_detector)
    assert [t["rom"] for t in items] == ["afm_113b", "mm_109c"]
    assert items[0]["name"].startswith("Attack from Mars")


def test_suggest_table_rom_match():
    items = colorization_service.list_tables(_fake_tables(), rom_detector=_detector)
    match = colorization_service.suggest_table("afm_113b.cRZ", items)
    assert match is not None and match["id"] == 1


def test_suggest_table_name_match():
    items = colorization_service.list_tables(_fake_tables(), rom_detector=_detector)
    match = colorization_service.suggest_table("Medieval Madness.crz", items)
    assert match is not None and match["id"] == 2


def test_suggest_table_no_match():
    items = colorization_service.list_tables(_fake_tables(), rom_detector=_detector)
    assert colorization_service.suggest_table("totally_unrelated.cRZ", items) is None
    assert colorization_service.suggest_table("", items) is None


# ── Drop flow ───────────────────────────────────────────────────────


def _target(tmp_path, rom="afm_113b", name="Attack from Mars (Bally 1995)"):
    folder = tmp_path / "tables" / name
    folder.mkdir(parents=True, exist_ok=True)
    return {"id": 1, "name": name, "folder": str(folder), "rom": rom}


def _altcolor(target):
    return (
        Path(target["folder"]) / "pinmame" / "altcolor" / target["rom"]
    )


def test_drop_pac_renamed_to_rom(tmp_path, fake_serum):
    target = _target(tmp_path)
    pac = make_pac(tmp_path / "some download name.pac")

    result = colorization_service.handle_drop(
        pac, pac.name, target, DUMMY_KEY_HEX
    )
    assert result["success"], result["error"]
    d = _altcolor(target)
    assert (d / "afm_113b.pal").read_bytes() == FAKE_PAL
    assert (d / "afm_113b.vni").read_bytes() == FAKE_ANIM
    assert result["outputs"] == ["afm_113b.pal", "afm_113b.vni"]
    assert result["replaced"] is False


def test_drop_pac_without_key(tmp_path):
    target = _target(tmp_path)
    pac = make_pac(tmp_path / "x.pac")

    result = colorization_service.handle_drop(pac, pac.name, target, "")
    assert result["success"] is False
    assert result["needs_key"] is True
    assert not _altcolor(target).exists()


def test_drop_uppercase_crz_routes_to_serum(tmp_path, fake_serum):
    target = _target(tmp_path)
    crz = tmp_path / "AFM_113B.CRZ"
    crz.write_bytes(b"serum")

    result = colorization_service.handle_drop(
        crz, crz.name, target, DUMMY_KEY_HEX
    )
    assert result["success"], result["error"]
    assert len(fake_serum) == 1
    assert (_altcolor(target) / "afm_113b.cROMc").read_bytes() == FAKE_CROMC


def test_drop_zip_with_crz_inside(tmp_path, fake_serum):
    target = _target(tmp_path)
    zip_path = tmp_path / "afm serum.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("nested/afm_113b.cRZ", b"serum")

    result = colorization_service.handle_drop(
        zip_path, zip_path.name, target, DUMMY_KEY_HEX
    )
    assert result["success"], result["error"]
    assert (_altcolor(target) / "afm_113b.cROMc").exists()


def test_drop_zip_with_ready_cromc_places_without_converting(tmp_path, fake_serum):
    target = _target(tmp_path)
    zip_path = tmp_path / "ready.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("whatever.cROMc", FAKE_CROMC)

    result = colorization_service.handle_drop(
        zip_path, zip_path.name, target, DUMMY_KEY_HEX
    )
    assert result["success"], result["error"]
    assert fake_serum == []  # no conversion happened
    assert (_altcolor(target) / "afm_113b.cROMc").read_bytes() == FAKE_CROMC


def test_drop_zip_with_ready_pair_renames_to_rom(tmp_path):
    target = _target(tmp_path)
    zip_path = tmp_path / "pair.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("colors.pal", FAKE_PAL)
        zf.writestr("colors.vni", FAKE_ANIM)

    result = colorization_service.handle_drop(
        zip_path, zip_path.name, target, DUMMY_KEY_HEX
    )
    assert result["success"], result["error"]
    d = _altcolor(target)
    assert (d / "afm_113b.pal").read_bytes() == FAKE_PAL
    assert (d / "afm_113b.vni").read_bytes() == FAKE_ANIM


def test_drop_zip_with_pin2dmd_pair_keeps_names(tmp_path):
    target = _target(tmp_path)
    zip_path = tmp_path / "pair.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("pin2dmd.pal", FAKE_PAL)
        zf.writestr("pin2dmd.vni", FAKE_ANIM)

    result = colorization_service.handle_drop(
        zip_path, zip_path.name, target, DUMMY_KEY_HEX
    )
    assert result["success"], result["error"]
    d = _altcolor(target)
    assert (d / "pin2dmd.pal").exists()
    assert (d / "pin2dmd.vni").exists()


def test_drop_collision_backs_up_existing(tmp_path, fake_serum):
    target = _target(tmp_path)
    d = _altcolor(target)
    d.mkdir(parents=True)
    old = d / "afm_113b.cROMc"
    old.write_bytes(b"OLD CONCENTRATE")

    crz = tmp_path / "afm_113b.cRZ"
    crz.write_bytes(b"serum")
    result = colorization_service.handle_drop(
        crz, crz.name, target, DUMMY_KEY_HEX
    )
    assert result["success"], result["error"]
    assert result["replaced"] is True
    assert "backed up" in result["note"]
    assert old.read_bytes() == FAKE_CROMC
    backups = list(d.glob("afm_113b.cROMc.before-dmd-converter-*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == b"OLD CONCENTRATE"


def test_drop_unsupported_type(tmp_path):
    target = _target(tmp_path)
    txt = tmp_path / "notes.txt"
    txt.write_text("hello")
    result = colorization_service.handle_drop(
        txt, txt.name, target, DUMMY_KEY_HEX
    )
    assert result["success"] is False
    assert ".txt" in result["error"]


def test_drop_refused_while_vpx_running(tmp_path, monkeypatch, fake_serum):
    target = _target(tmp_path)
    monkeypatch.setattr(colorization_service, "vpx_running", lambda: True)
    crz = tmp_path / "afm_113b.cRZ"
    crz.write_bytes(b"serum")
    result = colorization_service.handle_drop(
        crz, crz.name, target, DUMMY_KEY_HEX
    )
    assert result["success"] is False
    assert "running" in result["error"].lower()


# ── PAC key discovery ───────────────────────────────────────────────


def test_discover_key_from_dmddevice_ini(tmp_path, monkeypatch):
    from backend.services import vpmu_setup

    monkeypatch.setattr(vpmu_setup, "find_vpx_user_dir", lambda *a, **k: None)
    monkeypatch.setattr(vpmu_setup, "find_vpx_app", lambda *a, **k: None)
    tables = tmp_path / "vpinball"
    tables.mkdir()
    (tables / "dmddevice.ini").write_text(f"vni.key = {DUMMY_KEY_HEX}\n")

    key, source = colorization_service.discover_pac_key(tables)
    assert key == DUMMY_KEY_HEX
    assert source == "dmddevice.ini"


def test_discover_key_from_vpx_ini(tmp_path, monkeypatch):
    from backend.services import vpmu_setup

    user_dir = tmp_path / "10.9"
    user_dir.mkdir()
    (user_dir / "VPinballX.ini").write_text(
        f"[Plugin.VNI]\nPacKey = {DUMMY_KEY_HEX}\n"
    )
    monkeypatch.setattr(
        vpmu_setup, "find_vpx_user_dir", lambda *a, **k: user_dir
    )
    monkeypatch.setattr(vpmu_setup, "find_vpx_app", lambda *a, **k: None)

    key, source = colorization_service.discover_pac_key(tmp_path / "nowhere")
    assert key == DUMMY_KEY_HEX
    assert source == "VPinballX.ini"


def test_discover_key_none_found(tmp_path, monkeypatch):
    from backend.services import vpmu_setup

    monkeypatch.setattr(vpmu_setup, "find_vpx_user_dir", lambda *a, **k: None)
    monkeypatch.setattr(vpmu_setup, "find_vpx_app", lambda *a, **k: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    key, source = colorization_service.discover_pac_key(tmp_path / "empty")
    assert key is None and source is None
