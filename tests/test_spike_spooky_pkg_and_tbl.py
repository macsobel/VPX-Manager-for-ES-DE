"""End-to-end fixture tests for Spooky OpenPGP .pkg sets (halloween_119,
ultraman_119) and Dutch Pinball P-ROC set (tbl_115), plus frontend family
plumbing checks.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

from Crypto.Cipher import AES

from backend.services.spike import (
    family_builder,
    pkg,
    pyinstaller,
    set_builder,
    sets_db,
)


# ── Synthetic OpenPGP (RFC 4880) encryptor for test fixtures ───────────────


def _pgp_new_hdr(tag: int, length: int) -> bytes:
    first = 0xC0 | (tag & 0x3F)
    if length < 192:
        return bytes([first, length])
    if length < 8384:
        adj = length - 192
        return bytes([first, (adj >> 8) + 192, adj & 0xFF])
    return bytes([first, 255]) + struct.pack(">I", length)


def _encrypt_openpgp_aes256(
    payload: bytes,
    passphrase: str,
    *,
    s2k: int = 3,
    hash_alg: int = 8,  # SHA-256
    salt: bytes = b"01234567",
    count_byte: int = 0x10,  # small iteration count for fast tests
    filename: bytes = b"update.tar.gz",
) -> bytes:
    """Create a minimal RFC 4880 SKESK + SEIPD(v1) + Literal Data message."""
    if s2k == 3:
        skesk_body = bytes([4, 9, 3, hash_alg]) + salt + bytes([count_byte])
    elif s2k == 1:
        skesk_body = bytes([4, 9, 1, hash_alg]) + salt
    else:
        skesk_body = bytes([4, 9, 0, hash_alg])
    skesk = _pgp_new_hdr(3, len(skesk_body)) + skesk_body

    key = pkg._pgp_derive_key(s2k, hash_alg, salt, count_byte, passphrase)
    aes = AES.new(key, AES.MODE_ECB)

    lit_body = b"b" + bytes([len(filename)]) + filename + b"\x00\x00\x00\x00" + payload
    lit_pkt = _pgp_new_hdr(11, len(lit_body)) + lit_body

    # 16 random bytes + 2-byte repeat check
    rand16 = b"ABCDEFGHIJKLMNOP"
    plain = rand16 + rand16[14:16] + lit_pkt

    # OpenPGP CFB encrypt with zero IV
    prev = bytearray(16)
    ks = bytearray(aes.encrypt(bytes(prev)))
    at = 0
    ct = bytearray(len(plain))
    for i, b in enumerate(plain):
        if at == 16:
            ks = bytearray(aes.encrypt(bytes(prev)))
            at = 0
        c = b ^ ks[at]
        ct[i] = c
        prev[at] = c
        at += 1

    seipd_body = b"\x01" + bytes(ct)
    seipd = _pgp_new_hdr(18, len(seipd_body)) + seipd_body
    return skesk + seipd


def _make_tar_gz_bytes(members: dict[str, bytes]) -> bytes:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    gz_buf = io.BytesIO()
    with gzip.GzipFile(fileobj=gz_buf, mode="wb", mtime=0) as gz:
        gz.write(tar_buf.getvalue())
    return gz_buf.getvalue()


# ── Synthetic PyInstaller Python 2.7 binary builder for TBL fixtures ───────


def _marshal_py27_pyz_table(entries: dict[str, tuple[int, int, int]]) -> bytes:
    """Serialize {mod_name: (is_pkg, offset, packed_len)} in Python 2.7 marshal."""
    out = bytearray(b"{")
    for name, (is_pkg, offset, packed_len) in entries.items():
        name_b = name.encode("latin-1")
        out.extend(b"s" + struct.pack("<I", len(name_b)) + name_b)
        out.extend(b"(" + struct.pack("<I", 3))
        out.extend(b"i" + struct.pack("<i", is_pkg))
        out.extend(b"i" + struct.pack("<i", offset))
        out.extend(b"i" + struct.pack("<i", packed_len))
    out.extend(b"0")
    return bytes(out)


def _make_pyinstaller27_binary(
    scripts: dict[str, bytes],
    modules: dict[str, tuple[bool, bytes]],
) -> bytes:
    """Build a synthetic Linux ELF-like binary ending in a PyInstaller 2.7 CArchive."""
    # Build PYZ archive
    pyz_buf = bytearray(b"PYZ\x00\x03\xf3\x0d\x0a\x00\x00\x00\x00")
    pyz_toc_entries: dict[str, tuple[int, int, int]] = {}
    for mod_name, (is_pkg, code_bytes) in modules.items():
        packed = zlib.compress(code_bytes)
        pyz_toc_entries[mod_name] = (1 if is_pkg else 0, len(pyz_buf), len(packed))
        pyz_buf.extend(packed)
    table_off = len(pyz_buf)
    struct.pack_into(">I", pyz_buf, 8, table_off)
    pyz_buf.extend(_marshal_py27_pyz_table(pyz_toc_entries))
    pyz_bytes = bytes(pyz_buf)

    # Build CArchive data + TOC
    stub = b"\x7fELF" + b"\x00" * 60
    archive_data = bytearray()
    toc = bytearray()

    def _add_entry(name: str, data: bytes, type_ch: str, compress: bool = True):
        pos = len(archive_data)
        packed = zlib.compress(data) if compress else data
        archive_data.extend(packed)
        name_b = name.encode("latin-1") + b"\x00"
        entry_len = 18 + len(name_b)
        toc.extend(
            struct.pack(
                ">IIIIBB",
                entry_len,
                pos,
                len(packed),
                len(data),
                1 if compress else 0,
                ord(type_ch),
            )
        )
        toc.extend(name_b)

    for sname, sdata in scripts.items():
        _add_entry(sname, sdata, "s", compress=True)
    _add_entry("out00-PYZ.pyz", pyz_bytes, "z", compress=False)

    toc_pos = len(archive_data)
    archive_data.extend(toc)
    cookie_len = 88
    total_len = len(archive_data) + cookie_len
    cookie = (
        b"MEI\x0c\x0b\x0a\x0b\x0e"
        + struct.pack(">IIII", total_len, toc_pos, len(toc), 27)
        + b"libpython2.7.so.1.0".ljust(64, b"\x00")
    )
    return stub + bytes(archive_data) + cookie


# ── Spooky OpenPGP .pkg builder tests ──────────────────────────────────────


def _spooky_pkg_db(main_bytes: bytes, dll_bytes: bytes):
    return SimpleNamespace(
        SPOOKY_SETS=[
            {
                "set": "halloween_119",
                "title": "Halloween (v1.19)",
                "code": "v1.19",
                "package": "code_H78",
                "files": [
                    ("game/code/uptest/main.x86_64", len(main_bytes), zlib.crc32(main_bytes) & 0xFFFFFFFF),
                    (
                        "game/code/uptest/main_Data/Managed/Assembly-CSharp.dll",
                        len(dll_bytes),
                        zlib.crc32(dll_bytes) & 0xFFFFFFFF,
                    ),
                ],
                "unity": {"version": "2022.3.36f1", "changeset": "95a4219250e5"},
                "family": "spooky",
                "input_kind": "pkg",
                "key_required": True,
                "parts": [{"kind": "unity_player", "detail": "Unity 2022.3.36f1", "approx_mb": 18}],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [{"width": 1280, "height": 720}],
            }
        ],
        PROC_SETS=[],
        SPIKE1_SETS=[],
        SPIKE2_SETS=[],
        CGC_SETS=[],
        PEDRETTI_SETS=[],
    )


def test_build_spooky_openpgp_pkg_end_to_end(tmp_path: Path):
    main_bytes = b"\x7fELF-halloween-main"
    dll_bytes = b"MZ-assembly-csharp-halloween"
    extra_bytes = b"config-defaults"
    tgz = _make_tar_gz_bytes({
        "uptest/main.x86_64": main_bytes,
        "uptest/main_Data/Managed/Assembly-CSharp.dll": dll_bytes,
        "config/default_highscores.config": extra_bytes,
    })
    secret = "TestPassphrase!42"
    pkg_path = tmp_path / "code_H78.pkg"
    pkg_path.write_bytes(_encrypt_openpgp_aes256(tgz, secret))
    db = _spooky_pkg_db(main_bytes, dll_bytes)

    assert pkg.openpgp_is_passphrase_file(pkg_path) is True
    assert pkg.openpgp_unreadable(pkg_path) == ""

    # Identify without key uses package prefix
    ident_no_key = set_builder.identify_source(pkg_path, db=db)
    assert ident_no_key["system"] == "spooky"
    assert ident_no_key["matched_set"] == "halloween_119"

    # Build through set_builder.build_set
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    res = set_builder.build_set(pkg_path, out_dir, db=db, key=secret)
    assert res["success"] is True, res
    assert res["set"] == "halloween_119"
    assert res["system"] == "spooky"
    assert secret not in str(res)

    out_zip = out_dir / "halloween_119.zip"
    assert out_zip.is_file()
    with zipfile.ZipFile(out_zip) as zf:
        assert set(zf.namelist()) == {
            "game/code/uptest/main.x86_64",
            "game/code/uptest/main_Data/Managed/Assembly-CSharp.dll",
            "game/code/config/default_highscores.config",
        }
        assert zf.read("game/code/uptest/main.x86_64") == main_bytes
        assert zf.read("game/code/uptest/main_Data/Managed/Assembly-CSharp.dll") == dll_bytes


def test_build_spooky_openpgp_pkg_wrong_key_missing_key_and_corrupted(tmp_path: Path):
    main_bytes = b"\x7fELF-halloween-main"
    dll_bytes = b"MZ-assembly-csharp-halloween"
    tgz = _make_tar_gz_bytes({
        "uptest/main.x86_64": main_bytes,
        "uptest/main_Data/Managed/Assembly-CSharp.dll": dll_bytes,
    })
    secret = "RightPassphrase"
    pkg_path = tmp_path / "code_H78.pkg"
    pkg_path.write_bytes(_encrypt_openpgp_aes256(tgz, secret))
    db = _spooky_pkg_db(main_bytes, dll_bytes)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Missing key
    res_no_key = set_builder.build_set(pkg_path, out_dir, db=db, key=None)
    assert res_no_key["success"] is False
    assert "passphrase" in (res_no_key["error"] or "").lower()

    # Wrong key
    res_wrong = set_builder.build_set(pkg_path, out_dir, db=db, key="WrongPassphrase")
    assert res_wrong["success"] is False
    assert "does not open" in (res_wrong["error"] or "").lower()
    assert "WrongPassphrase" not in str(res_wrong)

    # Corrupted payload inside valid OpenPGP envelope (not a gzipped tar)
    corrupt_path = tmp_path / "code_H78_corrupt.pkg"
    corrupt_path.write_bytes(_encrypt_openpgp_aes256(b"not-a-gzipped-tar", secret))
    res_corrupt = set_builder.build_set(corrupt_path, out_dir, db=db, key=secret)
    assert res_corrupt["success"] is False
    assert res_corrupt["error"]


# ── TBL (Dutch Pinball) P-ROC builder tests ────────────────────────────────


def _tbl_fixture(tmp_path: Path):
    start_py_src = b"print('start')\n"
    dp_main_code = b"fake-pyc-dp-main"
    game_main_code = b"fake-pyc-game-main"
    bowling_code = b"fake-pyc-bowling"
    requests_init_code = b"fake-pyc-requests-init"
    unused_code = b"fake-pyc-unused"

    start_bin = _make_pyinstaller27_binary(
        scripts={
            "pyiboot01_bootstrap": b"# bootstrap\n",
            "start": start_py_src + b"\x00",
        },
        modules={
            "dp.main": (False, dp_main_code),
            "game.main": (False, game_main_code),
            "game.modes.mech.bowling_stepper": (False, bowling_code),
            "requests": (True, requests_init_code),
            "unused_pkg.mod": (False, unused_code),
        },
    )
    machine_yaml = b"PRGame:\n  machineType: pdb\n"
    update_asset = b"updated-sound-from-1.15"

    pyc_hdr = b"\x03\xf3\x0d\x0a\x00\x00\x00\x00"
    dp_main_pyc = pyc_hdr + dp_main_code
    game_main_pyc = pyc_hdr + game_main_code
    bowling_pyc = pyc_hdr + bowling_code

    update_zip = tmp_path / "TBL-v1.15.zip"
    with zipfile.ZipFile(update_zip, "w") as zf:
        zf.writestr("1.15/config/machine.yaml", machine_yaml)
        zf.writestr("1.15/start", start_bin)
        zf.writestr("1.15/assets/sfx/override.wav", update_asset)

    cabinet_zip = tmp_path / "cabinet_game.zip"
    with zipfile.ZipFile(cabinet_zip, "w") as zf:
        # Older version folder (smaller delta)
        zf.writestr("game/1.10/start", b"old-start")
        zf.writestr("game/1.10/delta", b"1.10\n")
        zf.writestr("game/1.10/assets/sfx/version_only.wav", b"from-old-1.10")
        # Newer version folder (larger delta -> should win)
        zf.writestr("game/1.14/start", b"newer-start")
        zf.writestr("game/1.14/delta", b"1.10\n1.12\n1.14\n")
        zf.writestr("game/1.14/assets/sfx/override.wav", b"from-1.14-should-lose")
        zf.writestr("game/1.14/assets/sfx/version_only.wav", b"from-1.14-wins")
        zf.writestr("game/1.14/assets/sfx/ver_over_shared.wav", b"version-beats-shared")
        # Shared /game/assets
        zf.writestr("game/assets/sfx/ver_over_shared.wav", b"shared-loses")
        zf.writestr("game/assets/music/theme.ogg", b"shared-theme-ogg")

    def _rec(name: str, data: bytes):
        return (name, len(data), zlib.crc32(data) & 0xFFFFFFFF)

    db = SimpleNamespace(
        PROC_SETS=[
            {
                "set": "tbl_115",
                "title": "The Big Lebowski (1.15)",
                "code": "1.15",
                "package": "TBL-v1.15.zip",
                "maker": "Dutch Pinball",
                "folder": "code",
                "more_kit": "dp_python27_more",
                "update_folder": "1.15",
                "program": "start",
                "modules": ["dp", "game", "requests", "urllib3", "chardet", "six", "backports"],
                "cabinet_assets": True,
                "files": [
                    _rec("game/code/config/machine.yaml", machine_yaml),
                    _rec("game/code/start", start_bin),
                    _rec("game/code/start.py", start_py_src),
                    _rec("game/code/dp/main.pyc", dp_main_pyc),
                    _rec("game/code/game/main.pyc", game_main_pyc),
                    _rec("game/code/game/modes/mech/bowling_stepper.pyc", bowling_pyc),
                ],
                "unity": None,
                "family": "dutch_pinball",
                "input_kind": "zip",
                "key_required": False,
                "parts": [{"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 42}],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [{"width": 1366, "height": 512}],
            }
        ],
        SPOOKY_SETS=[],
        SPIKE1_SETS=[],
        SPIKE2_SETS=[],
        CGC_SETS=[],
        PEDRETTI_SETS=[],
    )
    return update_zip, cabinet_zip, db


def test_build_tbl_115_end_to_end_layout_and_precedence(tmp_path: Path):
    update_zip, cabinet_zip, db = _tbl_fixture(tmp_path)

    ident = set_builder.identify_source(update_zip, db=db)
    assert ident["system"] == "dutch_pinball"
    assert ident["matched_set"] == "tbl_115"

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    res = set_builder.build_set(
        update_zip,
        out_dir,
        db=db,
        key=None,
        cabinet_assets_path=cabinet_zip,
    )
    assert res["success"] is True, res
    assert res["set"] == "tbl_115"
    assert res["system"] == "dutch_pinball"

    out_zip = out_dir / "tbl_115.zip"
    assert out_zip.is_file()
    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        assert "game/code/config/machine.yaml" in names
        assert "game/code/start" in names
        assert "game/code/start.py" in names
        assert "game/code/pyiboot01_bootstrap.py" not in names
        assert "game/code/dp/main.pyc" in names
        assert "game/code/game/main.pyc" in names
        assert "game/code/game/modes/mech/bowling_stepper.pyc" in names
        assert "game/code/requests/__init__.pyc" in names
        assert "game/code/unused_pkg/mod.pyc" not in names
        # Asset precedence: update > newest version folder > shared
        assert zf.read("game/code/assets/sfx/override.wav") == b"updated-sound-from-1.15"
        assert zf.read("game/code/assets/sfx/version_only.wav") == b"from-1.14-wins"
        assert zf.read("game/code/assets/sfx/ver_over_shared.wav") == b"version-beats-shared"
        assert zf.read("game/code/assets/music/theme.ogg") == b"shared-theme-ogg"


def test_build_tbl_115_missing_cabinet_and_corrupted_inputs(tmp_path: Path):
    update_zip, cabinet_zip, db = _tbl_fixture(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Missing cabinet_assets_path
    res_missing = set_builder.build_set(update_zip, out_dir, db=db)
    assert res_missing["success"] is False
    assert "cabinet" in (res_missing["error"] or "").lower()

    # Corrupted cabinet zip (not a valid zip)
    bad_cab = tmp_path / "bad_cabinet.zip"
    bad_cab.write_bytes(b"corrupted-not-a-zip")
    res_bad_cab = set_builder.build_set(
        update_zip, out_dir, db=db, cabinet_assets_path=bad_cab
    )
    assert res_bad_cab["success"] is False
    assert res_bad_cab["error"]

    # Cabinet zip missing shared assets
    no_shared_cab = tmp_path / "no_shared.zip"
    with zipfile.ZipFile(no_shared_cab, "w") as zf:
        zf.writestr("game/1.14/start", b"bin")
        zf.writestr("game/1.14/assets/a.wav", b"data")
    res_no_shared = set_builder.build_set(
        update_zip, out_dir, db=db, cabinet_assets_path=no_shared_cab
    )
    assert res_no_shared["success"] is False
    assert "shared assets" in (res_no_shared["error"] or "").lower()

    # Corrupted PyInstaller binary (valid zip, bad start binary)
    bad_start = b"not-a-pyinstaller-binary"
    machine_yaml = b"PRGame:\n  machineType: pdb\n"
    bad_update = tmp_path / "TBL-v1.15-corrupt.zip"
    with zipfile.ZipFile(bad_update, "w") as zf:
        zf.writestr("1.15/config/machine.yaml", machine_yaml)
        zf.writestr("1.15/start", bad_start)
    db.PROC_SETS[0]["files"][1] = (
        "game/code/start",
        len(bad_start),
        zlib.crc32(bad_start) & 0xFFFFFFFF,
    )
    res_bad_prog = set_builder.build_set(
        bad_update, out_dir, db=db, cabinet_assets_path=cabinet_zip
    )
    assert res_bad_prog["success"] is False
    assert "pyinstaller" in (res_bad_prog["error"] or "").lower()


def test_frontend_dutch_pinball_plumbing():
    root = Path(__file__).resolve().parents[1]
    tables_js = (root / "frontend/pages/tables.js").read_text(encoding="utf-8")
    upload_js = (root / "frontend/pages/upload.js").read_text(encoding="utf-8")
    wizard_js = (root / "frontend/components/setup_wizard.js").read_text(encoding="utf-8")
    tools_js = (root / "frontend/pages/tools.js").read_text(encoding="utf-8")

    assert "dutch_pinball: 'Dutch Pinball (VPMU)'" in tables_js
    assert "status.set_info.family === 'dutch_pinball'" in tables_js
    assert "info.family === 'dutch_pinball'" in upload_js
    assert "Dutch Pinball" in wizard_js
    assert "Dutch Pinball" in tools_js


# ── Cabinet-assets auto-detection and spike_service end-to-end tests ───────


def test_detect_cabinet_assets_zip_rules(tmp_path: Path):
    from backend.services import spike_service

    tbl_entry = {
        "set": "tbl_115",
        "package": "TBL-v1.15.zip",
        "cabinet_assets": True,
    }
    other_entry = {
        "set": "houdini_211025",
        "package": "houdini-gamecode_21.10.25.pkg",
        "cabinet_assets": False,
    }

    # Own package zip alone -> zero candidates -> None (never mistaken for cabinet copy)
    own_zip = tmp_path / "TBL-v1.15.zip"
    own_zip.write_bytes(b"update")
    assert spike_service._detect_cabinet_assets_zip(tmp_path, tbl_entry, own_zip) is None

    # Exactly one other zip -> detected
    cab1 = tmp_path / "cabinet_game.zip"
    cab1.write_bytes(b"cab1")
    assert spike_service._detect_cabinet_assets_zip(tmp_path, tbl_entry, own_zip) == cab1

    # Set without cabinet_assets -> never triggers detection
    assert spike_service._detect_cabinet_assets_zip(tmp_path, other_entry, own_zip) is None

    # Two or more candidate zips -> ambiguous -> None (do not guess)
    cab2 = tmp_path / "cabinet_game_backup.zip"
    cab2.write_bytes(b"cab2")
    assert spike_service._detect_cabinet_assets_zip(tmp_path, tbl_entry, own_zip) is None


def test_spike_service_tbl_115_auto_detects_cabinet_zip_and_explicit_wins(
    tmp_path: Path, monkeypatch
):
    from backend.services import spike_service

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    update_zip, cabinet_zip, db = _tbl_fixture(src_dir)
    table_dir = tmp_path / "The Big Lebowski (Dutch Pinball 2019)"
    table_dir.mkdir(parents=True)
    # Place update zip and cabinet zip directly in table_dir (the UI folder flow)
    table_update = table_dir / "TBL-v1.15.zip"
    table_update.write_bytes(update_zip.read_bytes())
    table_cab = table_dir / "cabinet_game.zip"
    table_cab.write_bytes(cabinet_zip.read_bytes())

    monkeypatch.setattr(sets_db, "load_database", lambda *a, **kw: db)
    monkeypatch.setattr(
        spike_service, "_check_readiness", lambda: {"ready": True, "issues": []}
    )
    monkeypatch.setattr(
        spike_service,
        "table_spike_status",
        lambda folder: {
            "relevant": True,
            "system": "dutch_pinball",
            "required_set": "tbl_115",
            "set_status": "present"
            if (Path(folder) / "pinmame" / "roms" / "tbl_115.zip").is_file()
            else "needs_build",
            "message": "",
            "spike_files": [
                {"filename": "TBL-v1.15.zip", "kind": "vpmu_package", "location": "table"},
                {"filename": "cabinet_game.zip", "kind": "rom_zip", "location": "table"},
            ],
            "game_code": [],
            "conversion": {"state": "not_applicable"},
        },
    )

    # 1. Auto-detected single cabinet zip builds tbl_115.zip end to end
    res = spike_service.run_spike_pipeline(table_dir)
    assert res["success"] is True, res
    out_zip = table_dir / "pinmame" / "roms" / "tbl_115.zip"
    assert out_zip.is_file()
    with zipfile.ZipFile(out_zip) as zf:
        assert zf.read("game/code/assets/sfx/override.wav") == b"updated-sound-from-1.15"
        assert zf.read("game/code/assets/sfx/version_only.wav") == b"from-1.14-wins"
        assert zf.read("game/code/assets/music/theme.ogg") == b"shared-theme-ogg"
        assert "game/code/start.py" in zf.namelist()
        assert "game/code/dp/main.pyc" in zf.namelist()

    # 2. Explicitly supplied cabinet_assets_path wins even when 2 zips exist in table_dir
    out_zip.unlink()
    extra_cab = table_dir / "second_ambiguous.zip"
    extra_cab.write_bytes(b"not-a-valid-zip")
    # Without explicit path, 2 candidates -> unset -> fails with cabinet guidance
    res_ambig = spike_service.run_spike_pipeline(table_dir)
    assert res_ambig["success"] is False
    assert "cabinet" in (res_ambig["error"] or "").lower()
    # With explicit path -> wins and succeeds
    res_explicit = spike_service.run_spike_pipeline(
        table_dir, cabinet_assets_path=str(cabinet_zip)
    )
    assert res_explicit["success"] is True, res_explicit
    assert out_zip.is_file()

    # 3. Corrupted cabinet zip sitting as the sole candidate fails cleanly
    out_zip.unlink()
    extra_cab.unlink()
    table_cab.write_bytes(b"corrupted-cabinet-zip")
    res_corrupt = spike_service.run_spike_pipeline(table_dir)
    assert res_corrupt["success"] is False
    assert res_corrupt["error"]


# ── Bride of Pinbot 2.0 (bop2_121) builder tests ───────────────────────────


def _bop2_fixture(tmp_path: Path):
    start_py_src = b"print('bop2 start')\n"
    dp_main_code = b"fake-pyc-bop2-dp-main"
    game_main_code = b"fake-pyc-bop2-game-main"
    launcher_code = b"fake-pyc-bop2-launcher"
    requests_init_code = b"fake-pyc-bop2-requests"

    start_exe = _make_pyinstaller27_binary(
        scripts={"start": start_py_src + b"\x00"},
        modules={
            "dp.main": (False, dp_main_code),
            "game.main": (False, game_main_code),
            "game.modes.launcher": (False, launcher_code),
            "requests": (True, requests_init_code),
        },
    )
    machine_yaml = b"PRGame:\n  machineType: wpc\n"
    pinmame_exe = b"MZ-fake-pinmamep-exe"
    update_asset = b"bop2-1.21-updated-sound"

    pyc_hdr = b"\x03\xf3\x0d\x0a\x00\x00\x00\x00"
    dp_main_pyc = pyc_hdr + dp_main_code
    game_main_pyc = pyc_hdr + game_main_code
    launcher_pyc = pyc_hdr + launcher_code

    update_zip = tmp_path / "BOP2-v1.21.zip"
    with zipfile.ZipFile(update_zip, "w") as zf:
        zf.writestr("1.21/config/machine.yaml", machine_yaml)
        zf.writestr("1.21/start.exe", start_exe)
        zf.writestr("1.21/pinmame/pinmamep.exe", pinmame_exe)
        zf.writestr("1.21/assets/sfx/override.wav", update_asset)

    # Full version 1.16 update zip (top-level 1.16/ folder, no cabinet /game structure)
    full_ver_zip = tmp_path / "Bride_of_Pinbot_2.0-v1.16.zip"
    with zipfile.ZipFile(full_ver_zip, "w") as zf:
        zf.writestr("1.16/assets/sfx/override.wav", b"old-1.16-loses")
        zf.writestr("1.16/assets/sfx/base_only.wav", b"from-1.16-full-version")
        zf.writestr("1.16/fonts/bop2.ttf", b"font-from-1.16")

    # Cabinet /game copy with NO shared /game/assets (allowed when shared_assets=False)
    cab_no_shared_zip = tmp_path / "bop2_cabinet_no_shared.zip"
    with zipfile.ZipFile(cab_no_shared_zip, "w") as zf:
        zf.writestr("game/1.19/start.exe", b"cab-start-1.19")
        zf.writestr("game/1.19/delta", b"1.16\n1.19\n")
        zf.writestr("game/1.19/assets/sfx/override.wav", b"cab-1.19-loses")
        zf.writestr("game/1.19/assets/sfx/cab_only.wav", b"from-cab-version-folder")

    def _rec(name: str, data: bytes):
        return (name, len(data), zlib.crc32(data) & 0xFFFFFFFF)

    db = SimpleNamespace(
        PROC_SETS=[
            {
                "set": "bop2_121",
                "title": "Bride of Pinbot 2.0 (1.21)",
                "code": "1.21",
                "package": "BOP2-v1.21.zip",
                "maker": "Dutch Pinball",
                "folder": "code",
                "more_kit": "dp_python27_more",
                "update_folder": "1.21",
                "program": "start.exe",
                "modules": ["dp", "game", "requests"],
                "cabinet_assets": True,
                "shared_assets": False,
                "full_version": "1.16",
                "maker_pinmame": "pinmame/pinmamep.exe",
                "files": [
                    _rec("game/code/config/machine.yaml", machine_yaml),
                    _rec("game/code/start.exe", start_exe),
                    _rec("game/code/start.py", start_py_src),
                    _rec("game/code/dp/main.pyc", dp_main_pyc),
                    _rec("game/code/game/main.pyc", game_main_pyc),
                    _rec("game/code/game/modes/launcher.pyc", launcher_pyc),
                    _rec("game/code/pinmame/pinmamep.exe", pinmame_exe),
                ],
                "unity": None,
                "family": "dutch_pinball",
                "input_kind": "zip",
                "key_required": False,
                "parts": [{"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 42}],
                "playable": {"windows": True, "macos": False, "linux": False},
                "display_layout": [{"width": 1932, "height": 588}],
            }
        ],
        SPOOKY_SETS=[],
        SPIKE1_SETS=[],
        SPIKE2_SETS=[],
        CGC_SETS=[],
        PEDRETTI_SETS=[],
    )
    return update_zip, full_ver_zip, cab_no_shared_zip, db


def test_build_bop2_121_from_full_version_zip_and_no_shared_cabinet(tmp_path: Path):
    update_zip, full_ver_zip, cab_no_shared_zip, db = _bop2_fixture(tmp_path)

    # 1. Missing base zip offers full version 1.16's update (no em dashes)
    out_missing = tmp_path / "out_missing"
    out_missing.mkdir()
    res_missing = set_builder.build_set(update_zip, out_missing, db=db)
    assert res_missing["success"] is False
    err = res_missing["error"] or ""
    assert "full version 1.16's update" in err
    assert "\u2014" not in err

    # 2. Build using full-version 1.16 update zip as base (no cabinet /game structure)
    out_fv = tmp_path / "out_fv"
    out_fv.mkdir()
    res_fv = set_builder.build_set(
        update_zip, out_fv, db=db, cabinet_assets_path=full_ver_zip
    )
    assert res_fv["success"] is True, res_fv
    assert res_fv["set"] == "bop2_121"
    assert res_fv["system"] == "dutch_pinball"
    with zipfile.ZipFile(out_fv / "bop2_121.zip") as zf:
        assert zf.read("game/code/pinmame/pinmamep.exe") == b"MZ-fake-pinmamep-exe"
        assert zf.read("game/code/assets/sfx/override.wav") == b"bop2-1.21-updated-sound"
        assert zf.read("game/code/assets/sfx/base_only.wav") == b"from-1.16-full-version"
        assert zf.read("game/code/fonts/bop2.ttf") == b"font-from-1.16"
        assert "game/code/start.py" in zf.namelist()
        assert "game/code/game/modes/launcher.pyc" in zf.namelist()

    # 3. Build using cabinet copy with shared_assets=False and NO /game/assets
    out_cab = tmp_path / "out_cab"
    out_cab.mkdir()
    res_cab = set_builder.build_set(
        update_zip, out_cab, db=db, cabinet_assets_path=cab_no_shared_zip
    )
    assert res_cab["success"] is True, res_cab
    with zipfile.ZipFile(out_cab / "bop2_121.zip") as zf:
        assert zf.read("game/code/assets/sfx/override.wav") == b"bop2-1.21-updated-sound"
        assert zf.read("game/code/assets/sfx/cab_only.wav") == b"from-cab-version-folder"
