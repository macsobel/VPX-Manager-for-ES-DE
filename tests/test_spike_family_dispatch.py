"""Tests for family dispatch in set_builder.build_set and identify_source."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from test_spike_family_builder import (  # noqa: E402
    TEST_KEY_STR,
    _build_tar_gz_bytes,
    _build_zip_bytes,
    _encrypt_pkg,
    _make_fake_linux_kit,
    _proc_fixture,
    _scooby_fixture,
    _spooky_fixture,
)
from test_spike_family_images import (  # noqa: E402
    _make_fh2_card,
    _make_ihex,
    _mbr_image,
    _pedretti_fh2_setup,
    _pulpf_attempt,
    _pulpf_db,
    _write_tar_gz,
)
from test_spike_set_builder import Ext2Writer, build_image  # noqa: E402

from backend.services.spike import (  # noqa: E402
    family_recipes,
    pkg,
    set_builder,
)


def _write_fh2_packages(folder: Path, fx: dict, classic_bytes: bytes):
    fw_payload = (b"\xaa" * fx["classic_at"]) + classic_bytes + b"\xbb\xcc"
    fw_hex = _make_ihex(0x08000000, fw_payload)
    pkg_full = _write_tar_gz(
        folder / "pinball-fh2-10.code",
        {
            "update/pinball/pinterface": fx["pinterface_v1"],
            "update/Funhouse_20.pspack": fx["sound1"],
            "update/Funhouse_Original.pspack": fx["sound2"],
            "update/fast/fh_e112_f201.hex": fw_hex,
        },
    )
    pkg_update = _write_tar_gz(
        folder / "pinball-fh2-1010_1.code",
        {
            "update/pinball/pinterface": fx["pinterface_v2"],
        },
    )
    return pkg_full, pkg_update


def test_build_set_dispatches_cgc_pulp_fiction_image(tmp_path, monkeypatch):
    prog102 = b"pulpf-102-bin" * 10
    prog104 = b"pulpf-104-binary-longer" * 10
    shared_lib = b"shared-lib-bytes" * 8
    only102 = b"only-102-lib" * 5
    bnk_data = b"SOUND-BANK-DATA"

    monkeypatch.setattr(family_recipes, "CGC_ATTEMPTS", [_pulpf_attempt()])
    db = _pulpf_db(prog102, prog104, shared_lib, only102)

    fs = Ext2Writer()
    fs.add_file("/home/ubuntu/pin/pin", prog102)
    fs.add_file("/lib/libfoo.so", shared_lib)
    fs.add_file("/lib/libold102.so", only102)
    fs.add_file("/home/ubuntu/pin/data/music.bnk", bnk_data)

    img_path = tmp_path / "emmc_dump.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    out_dir = tmp_path / "out"
    res = set_builder.build_set(img_path, out_dir, db=db)
    assert res["success"] is True, res
    assert res["system"] == "cgc"
    assert res["set"] == "pulpf_102"
    assert (out_dir / "pulpf_102.zip").is_file()


def test_build_set_dispatches_spooky_ed(tmp_path):
    db, members = _spooky_fixture()
    ed_path = tmp_path / "2026.10.30.ed"
    ed_path.write_bytes(_build_tar_gz_bytes(members))
    out_dir = tmp_path / "out"

    res = set_builder.build_set(ed_path, out_dir, db=db)
    assert res["success"] is True, res
    assert res["system"] == "spooky"
    assert res["set"] == "evildead_261030"
    assert (out_dir / "evildead_261030.zip").is_file()


def test_build_set_dispatches_spooky_scooby(tmp_path):
    db, members = _scooby_fixture()
    scooby_path = tmp_path / "2024.06.01.scooby"
    scooby_path.write_bytes(_build_tar_gz_bytes(members))
    out_dir = tmp_path / "out"

    res = set_builder.build_set(scooby_path, out_dir, db=db)
    assert res["success"] is True, res
    assert res["system"] == "spooky"
    assert res["set"] == "scooby_240601"
    assert (out_dir / "scooby_240601.zip").is_file()


def test_build_set_dispatches_proc_pkg_key_flow(tmp_path, monkeypatch):
    db, members = _proc_fixture()
    kit_rows, artifacts = _make_fake_linux_kit()
    monkeypatch.setattr(family_recipes, "PYTHON27_KIT_LINUX", kit_rows)
    by_url = {r["url"]: artifacts[r["file"]] for r in kit_rows}

    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(members), pkg.pkg_key(TEST_KEY_STR))
    )
    out_dir = tmp_path / "out"
    parts_root = tmp_path / "parts"

    res_no_key = set_builder.build_set(pkg_path, out_dir, db=db)
    assert res_no_key["success"] is False
    assert "is encrypted with a key VPMU does not have" in res_no_key["error"]

    def fake_fetcher(url, dest_path, size):
        Path(dest_path).write_bytes(by_url[url])

    res_with_key = set_builder.build_set(
        pkg_path,
        out_dir,
        db=db,
        key=TEST_KEY_STR,
        parts_consent=True,
        parts_root=parts_root,
        fetcher=fake_fetcher,
    )
    assert res_with_key["success"] is True, res_with_key
    assert res_with_key["system"] == "spooky"
    assert res_with_key["set"] == "acnc_1105"
    assert (out_dir / "acnc_1105.zip").is_file()


def test_build_set_dispatches_pedretti_code_with_sibling_card(
    tmp_path, monkeypatch
):
    classic_bytes = b"FUNHOUSE-L9-CLASSIC-ROM-DATA"
    fx = _pedretti_fh2_setup(monkeypatch, classic_bytes)

    raw_card = _make_fh2_card(tmp_path / "raw_card.img", fx)
    card_zip = tmp_path / "sdcard10.zip"
    with zipfile.ZipFile(card_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(raw_card, arcname="sdcard10.img")
    raw_card.unlink()

    pkg_full, _pkg_update = _write_fh2_packages(tmp_path, fx, classic_bytes)

    out_dir = tmp_path / "out"
    res = set_builder.build_set(pkg_full, out_dir, db=fx["db"])
    assert res["success"] is True, res
    assert res["system"] == "pedretti"
    assert res["set"] == "fh2_11"
    assert (out_dir / "fh2_11.zip").is_file()


def test_build_set_dispatches_pedretti_card_route_with_expected_set(
    tmp_path, monkeypatch
):
    classic_bytes = b"FUNHOUSE-L9-CLASSIC-ROM-DATA"
    fx = _pedretti_fh2_setup(monkeypatch, classic_bytes)
    card_path = _make_fh2_card(tmp_path / "sdcard10.img", fx)
    _write_fh2_packages(tmp_path, fx, classic_bytes)

    out_dir = tmp_path / "out"
    res = set_builder.build_set(
        card_path, out_dir, expected_set="fh2_11", db=fx["db"]
    )
    assert res["success"] is True, res
    assert res["system"] == "pedretti"
    assert res["set"] == "fh2_11"
    assert (out_dir / "fh2_11.zip").is_file()


def test_build_set_plain_unknown_image_returns_spike2_no_set_error(tmp_path):
    fs = Ext2Writer()
    fs.add_file("/readme.txt", b"not a pinball image")
    img_path = tmp_path / "unknown.img"
    img_path.write_bytes(_mbr_image(fs.render()))

    res = set_builder.build_set(img_path, tmp_path / "out")
    assert res["success"] is False
    assert res["system"] == "spike2"
    assert res["error"] == set_builder._NO_SET_ERROR


def test_build_set_stern_spike2_image_still_builds(tmp_path):
    img_path, fake_db = build_image(tmp_path)

    # First verify the synthetic Spike 2 image builds with its fake DB.
    res_fake = set_builder.build_set(
        img_path, tmp_path / "out_fake", db=fake_db
    )
    assert res_fake["success"] is True, res_fake
    assert res_fake["system"] == "spike2"
    assert res_fake["set"] == "test_100h"

    # Also test against the real shipped database: the synthetic fixture
    # does not match a real Stern set, so verify it stays on the spike2
    # path and does not return a family error.
    res_real = set_builder.build_set(img_path, tmp_path / "out_real")
    if res_real["success"]:
        assert res_real["system"] == "spike2"
    else:
        assert res_real["system"] == "spike2"
        assert res_real["error"] == set_builder._NO_SET_ERROR


def test_identify_source_family_packages(tmp_path, monkeypatch):
    # .ed fixture
    ed_db, ed_members = _spooky_fixture()
    ed_path = tmp_path / "2026.10.30.ed"
    ed_path.write_bytes(_build_tar_gz_bytes(ed_members))
    ed_info = set_builder.identify_source(ed_path, db=ed_db)
    assert ed_info["system"] == "spooky"
    assert ed_info["source"] == "ed"
    assert ed_info["matched_set"] == "evildead_261030"
    assert ed_info["candidate_sets"] == ["evildead_261030"]
    assert ed_info["game_file_count"] == len(ed_members)
    assert ed_info["kernel_found"] is False
    assert ed_info["root_partition_found"] is False

    # .scooby fixture
    scooby_db, scooby_members = _scooby_fixture()
    scooby_path = tmp_path / "2024.06.01.scooby"
    scooby_path.write_bytes(_build_tar_gz_bytes(scooby_members))
    scooby_info = set_builder.identify_source(scooby_path, db=scooby_db)
    assert scooby_info["system"] == "spooky"
    assert scooby_info["source"] == "scooby"
    assert scooby_info["matched_set"] == "scooby_240601"
    assert scooby_info["candidate_sets"] == ["scooby_240601"]
    assert scooby_info["game_file_count"] == len(scooby_members)
    assert scooby_info["kernel_found"] is False
    assert scooby_info["root_partition_found"] is False

    # .pkg fixture without key (matched by file name) and with key
    proc_db, proc_members = _proc_fixture()
    pkg_path = tmp_path / "ac-gamecode.pkg"
    pkg_path.write_bytes(
        _encrypt_pkg(_build_zip_bytes(proc_members), pkg.pkg_key(TEST_KEY_STR))
    )
    pkg_info_no_key = set_builder.identify_source(pkg_path, db=proc_db)
    assert pkg_info_no_key["system"] == "spooky"
    assert pkg_info_no_key["source"] == "pkg"
    assert pkg_info_no_key["matched_set"] == "acnc_1105"
    assert pkg_info_no_key["candidate_sets"] == ["acnc_1105"]
    assert pkg_info_no_key["game_file_count"] == 0

    pkg_info_key = set_builder.identify_source(
        pkg_path, db=proc_db, key=TEST_KEY_STR
    )
    assert pkg_info_key["system"] == "spooky"
    assert pkg_info_key["source"] == "pkg"
    assert pkg_info_key["matched_set"] == "acnc_1105"
    assert pkg_info_key["game_file_count"] == len(proc_members)

    # .code fixture under monkeypatched tables
    fx = _pedretti_fh2_setup(monkeypatch, b"CLASSIC-DATA")
    code_path = tmp_path / "pinball-fh2-10.code"
    code_path.write_bytes(b"placeholder")
    code_info = set_builder.identify_source(code_path, db=fx["db"])
    assert code_info["system"] == "pedretti"
    assert code_info["source"] == "code"
    assert code_info["matched_set"] == "fh2_11"
    assert code_info["candidate_sets"] == ["fh2_11"]
    assert code_info["game_file_count"] == 0
    assert code_info["kernel_found"] is False
    assert code_info["root_partition_found"] is False
