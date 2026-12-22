"""Tests for Spike 1 service behaviour (spike_service + friends).

Synthetic fixtures only: sidecar scripts, small hand-made zips, and
fake VPX user folders. The one exception is a skip-if-absent check
against the Phase 1 reference set in ~/workspace/spike1-test, which
verifies real-world recognition when the corpus is on this machine.
"""

import asyncio
import json
import logging
import sys
import zipfile
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_spike1_spk import build_spk  # noqa: E402

from backend.services import spike_service  # noqa: E402
from backend.services.spike import set_builder  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
CORPUS_ZIP = Path.home() / "workspace" / "spike1-test" / "gbust_117h.zip"


# ── Filename parsing ────────────────────────────────────────────────


@pytest.mark.parametrize("name,game,edition,version", [
    ("ghostbusters_le-1_17.iso", "ghostbusters", "le", "1.17.0"),
    ("ghostbusters_le-1_17.iso.zip", "ghostbusters", "le", "1.17.0"),
    ("Ghostbusters_le-1_17_0.spk", "ghostbusters", "le", "1.17.0"),
    ("Ghostbusters_le-1_17_0.spk.zip", "ghostbusters", "le", "1.17.0"),
    ("uncanny_xmen_pro-0_98_0.spk.zip", "uncanny_xmen", "pro", "0.98.0"),
    ("GOT_LE-1_37_0.spk", "got", "le", "1.37.0"),
    ("WN-1_55_0.spk", "wn", None, "1.55.0"),
    ("KISS_LE-1_41_0.spk", "kiss", "le", "1.41.0"),
    ("ghostbusters_pro-1_17.raw", "ghostbusters", "pro", "1.17.0"),
])
def test_parse_spike1_filename(name, game, edition, version):
    parsed = spike_service.parse_spike1_filename(name)
    assert parsed == {"game": game, "edition": edition, "version": version}


@pytest.mark.parametrize("name", [
    "star_wars_le-1_31_0.Release.8G.sdcard.raw.zip",  # Spike 2
    "gbust_117h.zip",                                  # a built set
    "readme.txt",
    "game-1.zip",                                      # no minor version
])
def test_parse_spike1_filename_rejects(name):
    assert spike_service.parse_spike1_filename(name) is None


# ── Wiring ──────────────────────────────────────────────────────────


def test_wiring_spike1_vbs_loader_forms():
    for loader in (
        'ExecuteGlobal GetTextFile("spike1.vbs")',
        "LoadVPM 'spike1.vbs'",
        'Controller.Load("spike1.vbs")',
    ):
        script = f'Const cGameName = "gbust_117h"\n{loader}\n'
        check = spike_service.check_wiring(script)
        assert check["wiring"] == "spike1", loader
        assert check["system"] == "spike1"
        assert spike_service._required_set_from_check(check) == "gbust_117h"


def test_wiring_spike1_by_set_name_alone():
    check = spike_service.check_wiring('Const cGameName = "wnbjm_155"\n')
    assert check["wiring"] == "spike1"


def test_wiring_commented_cgame_name_never_wins():
    # Spike 1 scripts in the wild carry the other edition's cGameName
    # commented out; the first COMMENTED line must not win.
    script = (
        "' Const cGameName = \"gbust_117\"  ' Pro\n"
        'Const cGameName = "gbust_117h"\n'
        'ExecuteGlobal GetTextFile("spike1.vbs")\n'
    )
    check = spike_service.check_wiring(script)
    assert check["c_game_name"] == "gbust_117h"
    assert check["wiring"] == "spike1"


def test_is_spike2_table_filters_by_system():
    assert spike_service._is_spike2_table("gbust_117h", "spike1") is False
    assert spike_service._is_spike2_table("gbust_117h", "wired") is False
    assert spike_service._is_spike2_table("swars_131h", "wired") is True
    assert spike_service._is_spike1_table("gbust_117h", "wired") is True
    assert spike_service._is_spike1_table("swars_131h", "wired") is False


# ── Classification ──────────────────────────────────────────────────


def _write_zip(path, entries, compression=zipfile.ZIP_STORED):
    with zipfile.ZipFile(path, "w", compression=compression) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def test_classify_spike3_refusal(tmp_path):
    path = tmp_path / "pokemon_le-0_87_0_spike3.Release.zip"
    path.write_bytes(b"")
    result = spike_service.classify_game_code_file(path, "gbust_117h")
    assert result["state"] == "incompatible"
    assert "Spike 3" in result["detail"]
    assert "PinMAME doesn't emulate" in result["detail"]


def test_classify_7z_explains(tmp_path):
    path = tmp_path / "ghostbusters_le-1_17.7z"
    path.write_bytes(b"7z fake")
    result = spike_service.classify_game_code_file(path, "gbust_117h")
    assert result["state"] == "not_game_code"
    assert ".7z" in result["detail"]


def test_classify_prebuilt_shape_only_set_by_stem(tmp_path):
    # A pre-built set PinMAME accepts (e.g. gbust_112.zip) whose exact
    # contents the database can't verify: structural recognition by
    # shape, identity by file name.
    path = _write_zip(tmp_path / "gbust_112.zip",
                      {"game": b"g" * 10, "image.bin": b"i" * 20})
    match = spike_service.classify_game_code_file(path, "gbust_112")
    assert match["state"] == "match"
    assert match["set"] == "gbust_112"
    other = spike_service.classify_game_code_file(path, "gbust_117h")
    assert other["state"] == "incompatible"
    assert other["set"] == "gbust_112"


def _smallest_real_set():
    return min(set_builder.spike1_sets(),
               key=lambda s: sum(sz for _n, sz, _c in s["files"]))


def test_classify_modified_set_is_never_trusted(tmp_path):
    entry = _smallest_real_set()
    entries = {name: b"\x00" * size for name, size, _c in entry["files"]}
    path = _write_zip(tmp_path / "some_name.zip", entries,
                      compression=zipfile.ZIP_DEFLATED)
    rec = spike_service._spike1_set_zip_info(path)
    assert rec is not None and rec["state"] == "modified"
    assert rec["set"] == entry["set"]
    result = spike_service.classify_game_code_file(path, entry["set"])
    assert result["state"] == "unrecognized"
    assert "modified or mismatched" in result["detail"]


def test_recognition_tolerates_junk_and_dot_slash(tmp_path):
    path = _write_zip(tmp_path / "gbust_112.zip", {
        "./game": b"g" * 10,
        "./image.bin": b"i" * 20,
        "__MACOSX/._game": b"junk",
        ".DS_Store": b"junk",
    })
    rec = spike_service._spike1_set_zip_info(path)
    assert rec is not None and rec["state"] == "shape_only"


def test_directory_match_wording_says_what_was_checked(tmp_path, monkeypatch):
    # Mega-pass Medium: recognition reads only the zip directory, so
    # the state is "directory_match" (not "verified") and the user-
    # facing detail says exactly what was checked.
    files = {"game": b"g" * 10, "image.bin": b"i" * 20}
    fake_sets = [{
        "set": "fake_100h", "folder": "fake", "video_key": False,
        "files": [(n, len(d), zlib.crc32(d) & 0xFFFFFFFF)
                  for n, d in files.items()],
    }]
    monkeypatch.setattr(set_builder, "spike1_sets",
                        lambda db=None: fake_sets)
    path = _write_zip(tmp_path / "whatever.zip", files)
    rec = spike_service._spike1_set_zip_info(path)
    assert rec is not None and rec["state"] == "directory_match"
    result = spike_service.classify_game_code_file(path, "fake_100h")
    assert result["state"] == "match"
    assert "matches the fake_100h set definition" in result["detail"]
    assert "zip directory" in result["detail"]
    assert "contents were not read" in result["detail"]


def test_nested_zip_is_not_a_spike1_set(tmp_path):
    path = _write_zip(tmp_path / "wrapped.zip", {
        "gbust_112/game": b"g" * 10,
        "gbust_112/image.bin": b"i" * 20,
    })
    assert spike_service._spike1_set_zip_info(path) is None


def test_classify_spk_named_but_contents_differ(tmp_path):
    groups = [("ghostbusters_le", [
        ("ghostbusters_le/game", b"g" * 10, None),
        ("ghostbusters_le/image.bin", b"i" * 10, None),
    ])]
    path = build_spk(tmp_path / "Ghostbusters_le-1_17_0.spk", groups)
    result = spike_service.classify_game_code_file(path, "gbust_117h")
    assert result["state"] == "unrecognized"
    assert "named for gbust_117h" in result["detail"]


def test_classify_delta_spk(tmp_path):
    groups = [("ghostbusters_le", [
        ("ghostbusters_le/game", b"g" * 10, None),
    ])]
    path = build_spk(tmp_path / "Ghostbusters_le-1_17_1.spk", groups)
    result = spike_service.classify_game_code_file(path, "gbust_117h")
    assert result["state"] == "unrecognized"
    assert "update-only (delta)" in result["detail"]


def test_classify_spike2_split_spk_zip_rejected_with_sdcard_hint(tmp_path):
    path = _write_zip(tmp_path / "uncanny_xmen_pro-0_98_0.spk.zip", {
        "uncanny_xmen_pro-0_98_0.spk.002.000": b"hsqs" + b"\x00" * 64,
        "uncanny_xmen_pro-0_98_0.spk.002.001": b"\x00" * 64,
    })
    info = spike_service.inspect_spike_file(path)
    assert info["kind"] == "spk"
    assert info["system"] == "spike2"
    assert info["game"] == "uncanny_xmen"
    assert info["edition"] == "pro"
    assert info["version"] == "0.98.0"

    result = spike_service.classify_game_code_file(path, "uxm_098")
    assert result["state"] == "incompatible"
    assert result["set"] is None
    assert "USB update" in result["detail"]
    assert "uncanny_xmen_pro-0_98_0.Release.*G.sdcard.raw.zip" in result["detail"]


def test_classify_spike2_loose_squashfs_spk_rejected(tmp_path):
    path = tmp_path / "uncanny_xmen_pro-0_98_0.spk"
    path.write_bytes(b"hsqs" + b"\x00" * 64)
    info = spike_service.inspect_spike_file(path)
    assert info["kind"] == "spk"
    assert info["system"] == "spike2"
    result = spike_service.classify_game_code_file(path, "uxm_098")
    assert result["state"] == "incompatible"
    assert "SD-card image" in result["detail"]


def test_inspect_spike1_spk_zip(tmp_path):
    groups = [("ghostbusters_le", [
        ("ghostbusters_le/game", b"g" * 10, None),
        ("ghostbusters_le/image.bin", b"i" * 10, None),
    ])]
    raw_spk = build_spk(tmp_path / "Ghostbusters_le-1_17_0.spk", groups)
    zip_path = tmp_path / "Ghostbusters_le-1_17_0.spk.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(raw_spk, arcname="Ghostbusters_le-1_17_0.spk")
    info = spike_service.inspect_spike_file(zip_path)
    assert info["kind"] == "spk"
    assert info["system"] == "spike1"
    assert info["game"] == "ghostbusters"
    assert info["edition"] == "le"
    assert info["version"] == "1.17.0"


@pytest.mark.skipif(not CORPUS_ZIP.is_file(),
                    reason="Phase 1 reference corpus not on this machine")
def test_reference_set_zip_directory_matches():
    rec = spike_service._spike1_set_zip_info(CORPUS_ZIP)
    assert rec is not None
    assert rec["state"] == "directory_match"
    assert rec["set"] == "gbust_117h"
    result = spike_service.classify_game_code_file(CORPUS_ZIP, "gbust_117h")
    assert result["state"] == "match"


# ── Spike 1 readiness ───────────────────────────────────────────────


def _fake_vpx(tmp_path, version, with_script=True):
    user_dir = tmp_path / version
    (user_dir / "scripts").mkdir(parents=True)
    if with_script:
        (user_dir / "scripts" / "spike1.vbs").write_text("' spike1\n")
    return user_dir


def test_spike1_readiness_ready_on_109(tmp_path):
    user_dir = _fake_vpx(tmp_path, "10.9")
    r = spike_service.check_spike1_readiness(
        user_dir=str(user_dir), app=None, home=str(tmp_path),
        os_name="Linux")
    assert r is not None and r["ready"] is True
    assert r["vpx_version"] == "10.9"


def test_spike1_readiness_never_ready_on_108(tmp_path):
    user_dir = _fake_vpx(tmp_path, "10.8")
    r = spike_service.check_spike1_readiness(
        user_dir=str(user_dir), app=None, home=str(tmp_path),
        os_name="Linux")
    assert r is not None and r["ready"] is False
    assert "vpx_version" in r["missing"]
    assert "10.9" in r["message"]


def test_spike1_readiness_missing_script(tmp_path):
    user_dir = _fake_vpx(tmp_path, "10.9", with_script=False)
    r = spike_service.check_spike1_readiness(
        user_dir=str(user_dir), app=None, home=str(tmp_path),
        os_name="Linux")
    assert r is not None and r["ready"] is False
    assert "script:spike1.vbs" in r["missing"]


def test_spike1_readiness_none_without_vpx(tmp_path):
    r = spike_service.check_spike1_readiness(
        home=str(tmp_path), os_name="Linux")
    assert r is None


# ── Table status + pipeline ─────────────────────────────────────────


def _spike1_table(tmp_path, cgame="gbust_117h", name="Ghostbusters"):
    folder = tmp_path / name
    folder.mkdir()
    (folder / f"{name}.vpx").write_bytes(b"")
    (folder / f"{name}.vbs").write_text(
        f'Const cGameName = "{cgame}"\n'
        'ExecuteGlobal GetTextFile("spike1.vbs")\n')
    return folder


def test_status_spike1_table(monkeypatch, tmp_path):
    monkeypatch.setattr(spike_service, "check_spike1_readiness",
                        lambda **kw: None)
    folder = _spike1_table(tmp_path)
    status = spike_service.table_spike_status(folder)
    assert status["relevant"] is True
    assert status["system"] == "spike1"
    assert status["required_set"] == "gbust_117h"
    assert status["set_status"] == "missing"
    assert status["is_spike2"] is False
    assert status["nix"] is None
    assert status["expected"]["system"] == "spike1"


def test_status_video_key_set(monkeypatch, tmp_path):
    monkeypatch.setattr(spike_service, "check_spike1_readiness",
                        lambda **kw: None)
    folder = _spike1_table(tmp_path, cgame="wwe_135h", name="WWE")
    roms = folder / "pinmame" / "roms"
    roms.mkdir(parents=True)
    _write_zip(roms / "wwe_135h.zip",
               {"game": b"g" * 10, "image.bin": b"i" * 20})
    status = spike_service.table_spike_status(folder)
    assert status["set_status"] == "present"
    assert status["video_key"] is True
    assert "wwe_135h.txt" in status["message"]


def _wwe_table_with_set(monkeypatch, tmp_path):
    monkeypatch.setattr(spike_service, "check_spike1_readiness",
                        lambda **kw: None)
    folder = _spike1_table(tmp_path, cgame="wwe_135h", name="WWE")
    roms = folder / "pinmame" / "roms"
    roms.mkdir(parents=True)
    _write_zip(roms / "wwe_135h.zip",
               {"game": b"g" * 10, "image.bin": b"i" * 20})
    return folder, roms


def test_status_video_key_file_states(monkeypatch, tmp_path):
    folder, roms = _wwe_table_with_set(monkeypatch, tmp_path)
    key_file = roms / "wwe_135h.txt"

    # Missing .txt
    status = spike_service.table_spike_status(folder)
    assert status["video_key_file"] == "missing"
    assert "This set also needs its video key file:" in status["message"]
    assert "holds no video key" not in status["message"]

    # Junk .txt -> invalid
    key_file.write_text("not a hex key at all\n", encoding="ascii")
    status = spike_service.table_spike_status(folder)
    assert status["video_key_file"] == "invalid"
    assert (
        "The wwe_135h.txt in pinmame/roms holds no video key"
        in status["message"]
    )
    assert "This set also needs its video key file:" not in status["message"]

    # Valid 32 hex digits with spaces between byte pairs and trailing newline
    spaced = " ".join(f"{i:02x}" for i in range(16)) + "\n"
    key_file.write_text(spaced, encoding="ascii")
    status = spike_service.table_spike_status(folder)
    assert status["video_key_file"] == "ok"
    assert "This set also needs its video key file:" not in status["message"]
    assert "holds no video key" not in status["message"]


def test_set_video_key_writes_digits(monkeypatch, tmp_path):
    folder, roms = _wwe_table_with_set(monkeypatch, tmp_path)
    digits = "".join(f"{i:02x}" for i in range(16))
    typed = " ".join(f"0x{digits[i:i + 2]}" for i in range(0, 32, 2))

    res = spike_service.set_video_key(folder, typed)
    assert res["success"] is True, res
    assert (roms / "wwe_135h.txt").read_bytes() == (digits + "\n").encode("ascii")
    assert res["status"]["video_key_file"] == "ok"


def test_set_video_key_refuses_bad_format_and_writes_nothing(monkeypatch, tmp_path):
    folder, roms = _wwe_table_with_set(monkeypatch, tmp_path)

    res = spike_service.set_video_key(folder, "zzzz-not-hex")
    assert res["success"] is False
    assert "That is not such a key." in res["error"]
    assert not (roms / "wwe_135h.txt").exists()


def test_set_video_key_leaves_valid_file_alone(monkeypatch, tmp_path):
    folder, roms = _wwe_table_with_set(monkeypatch, tmp_path)
    key_file = roms / "wwe_135h.txt"
    original_bytes = ("11" * 16 + "\n").encode("ascii")
    key_file.write_bytes(original_bytes)
    original_mtime = key_file.stat().st_mtime_ns

    res = spike_service.set_video_key(folder, "22" * 16)
    assert res["success"] is True
    assert "beside the set already." in res["message"]
    assert key_file.read_bytes() == original_bytes
    assert key_file.stat().st_mtime_ns == original_mtime


def test_set_video_key_replaces_invalid_file(monkeypatch, tmp_path):
    folder, roms = _wwe_table_with_set(monkeypatch, tmp_path)
    key_file = roms / "wwe_135h.txt"
    key_file.write_text("garbage\n", encoding="ascii")

    digits = "0123456789abcdef0123456789abcdef"
    res = spike_service.set_video_key(folder, digits)
    assert res["success"] is True, res
    assert key_file.read_bytes() == (digits + "\n").encode("ascii")
    assert res["status"]["video_key_file"] == "ok"


def test_set_video_key_wrong_table(monkeypatch, tmp_path):
    monkeypatch.setattr(spike_service, "check_spike1_readiness",
                        lambda **kw: None)
    folder = _spike1_table(tmp_path, cgame="gbust_117h", name="Ghostbusters")
    roms = folder / "pinmame" / "roms"
    roms.mkdir(parents=True)
    _write_zip(roms / "gbust_117h.zip",
               {"game": b"g" * 10, "image.bin": b"i" * 20})

    res = spike_service.set_video_key(folder, "ab" * 16)
    assert res["success"] is False


def test_video_key_never_leaks(monkeypatch, tmp_path, caplog):
    folder, roms = _wwe_table_with_set(monkeypatch, tmp_path)
    digits = "ab" * 16
    typed = " ".join(["0xab"] * 16)

    with caplog.at_level(logging.DEBUG):
        res = spike_service.set_video_key(folder, typed)

    assert res["success"] is True
    assert digits not in json.dumps(res)
    for record in caplog.records:
        assert digits not in record.getMessage()

    matches = []
    for p in folder.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            if digits.encode("ascii") in data:
                matches.append(p)
    assert matches == [roms / "wwe_135h.txt"]


def test_video_key_endpoint(monkeypatch, tmp_path):
    import backend.routers.tools as tools_router

    routes = [
        r for r in tools_router.router.routes
        if getattr(r, "path", None) == "/api/tools/spike/video-key"
        and "POST" in (getattr(r, "methods", None) or set())
    ]
    assert len(routes) == 1

    folder, roms = _wwe_table_with_set(monkeypatch, tmp_path)

    async def fake_table_folder(table_id):
        return folder if table_id == 42 else None

    monkeypatch.setattr(tools_router, "_spike_table_folder", fake_table_folder)

    digits = "cd" * 16
    req = tools_router.SpikeVideoKeyRequest(table_id=42, key=digits)
    res = asyncio.run(tools_router.set_spike_video_key(req))
    assert res["success"] is True
    assert (roms / "wwe_135h.txt").read_bytes() == (digits + "\n").encode("ascii")

    missing_req = tools_router.SpikeVideoKeyRequest(table_id=999, key=digits)
    missing_res = asyncio.run(tools_router.set_spike_video_key(missing_req))
    assert missing_res == {"success": False, "error": "Table not found"}


def test_pipeline_places_prebuilt_spike1_set(monkeypatch, tmp_path):
    monkeypatch.setattr(spike_service, "check_spike1_readiness",
                        lambda **kw: None)
    folder = _spike1_table(tmp_path)
    _write_zip(folder / "gbust_117h.zip",
               {"game": b"g" * 10, "image.bin": b"i" * 20})
    result = spike_service.run_spike_pipeline(folder)
    assert result["ran"] is True
    assert result["success"], result
    assert (folder / "pinmame" / "roms" / "gbust_117h.zip").is_file()
    stage_names = [s["name"] for s in result["stages"]]
    assert "ROM set" in stage_names
    # No VPMU stages of any kind for a Spike 1 table.
    assert not any("VPMU" in n or ".nix" in n for n in stage_names)
    assert result["status"]["system"] == "spike1"


def test_place_set_spike1_shape_only_and_modified(monkeypatch, tmp_path):
    folder = tmp_path / "T"
    folder.mkdir()
    _write_zip(folder / "gbust_112.zip",
               {"game": b"g" * 10, "image.bin": b"i" * 20})
    placed = spike_service.place_set(folder, "gbust_112.zip")
    assert placed["success"], placed
    assert (folder / "pinmame" / "roms" / "gbust_112.zip").is_file()

    entry = _smallest_real_set()
    entries = {name: b"\x00" * size for name, size, _c in entry["files"]}
    _write_zip(folder / "mystery.zip", entries,
               compression=zipfile.ZIP_DEFLATED)
    refused = spike_service.place_set(folder, "mystery.zip")
    assert not refused["success"]
    assert "modified or mismatched" in refused["error"]


# ── Rename / support copy ───────────────────────────────────────────


def test_tool_display_name_is_spike_vpmu():
    manifest = json.loads(
        (REPO / "backend/plugins/bundled/stern-spike-2/plugin.json")
        .read_text())
    assert manifest["id"] == "stern-spike-2"  # id unchanged
    assert manifest["name"] == "VPMU"
    assert "Spike 1 and Spike 2" in manifest["description"]
    catalog = json.loads(
        (REPO / "backend/plugins/plugins_catalog.json").read_text())
    entry = next(p for p in catalog["plugins"] if p["id"] == "stern-spike-2")
    assert entry["name"] == "VPMU"

    tools_js = (REPO / "frontend/pages/tools.js").read_text()
    assert "Manage the VPMU plugin and game database" in tools_js
    assert "Spike 1 (PinMAME)" in tools_js
    assert "VPX currently supports Spike 1 and Spike 2" in tools_js
    # The old tool titles are gone (the VPMU section's own "Runs Stern
    # Spike 2 tables" copy is legitimately Spike 2-specific and stays).
    assert "Configure Stern Spike 2" not in tools_js
    assert ">Stern Spike 2<" not in tools_js

    tables_js = (REPO / "frontend/pages/tables.js").read_text()
    assert "Wired for PinMAME (Spike 1)" in tables_js
    assert "Spike 1 (PinMAME)" in tables_js
