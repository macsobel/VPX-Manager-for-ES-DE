"""Tests for per-game VPMU ScoreView .nix display layouts.

Exercises the generalized layout API in backend/services/spike/nix_layout.py
against the real sets database (backend/services/spike/set_builder.py), plus
byte-for-byte regression pins for the existing Stern Spike 2 output.
"""

from pathlib import Path

import pytest

from backend.services.spike import nix_layout, set_builder


PER_FAMILY_CASES = [
    ("mmr_300", (1280, 320), [(1280, 320)], [(0, 0, 1280, 320)]),
    (
        "fh2_11",
        (1280, 1190),
        [(1280, 390), (480, 800)],
        [(0, 0, 1280, 390), (0, 390, 480, 800)],
    ),
    ("whirltc_070", (1280, 390), [(1280, 390)], [(0, 0, 1280, 390)]),
    ("totanr_0992", (1920, 445), [(1920, 445)], [(0, 0, 1920, 445)]),
    (
        "houdini_211025",
        (1368, 1248),
        [(1368, 768), (640, 480)],
        [(0, 0, 1368, 768), (0, 768, 640, 480)],
    ),
    ("hotwheels_211024", (1368, 768), [(1368, 768)], [(0, 0, 1368, 768)]),
    ("evildead_261030", (1280, 720), [(1280, 720)], [(0, 0, 1280, 720)]),
    ("acnc_1105", (1368, 768), [(1368, 768)], [(0, 0, 1368, 768)]),
    ("rickmorty_230322", (1368, 768), [(1368, 768)], [(0, 0, 1368, 768)]),
    (
        "scooby_260930",
        (1280, 1680),
        [(1280, 720), (540, 960)],
        [(0, 0, 1280, 720), (0, 720, 540, 960)],
    ),
]


@pytest.mark.parametrize("set_name,canvas,sizes,rects", PER_FAMILY_CASES)
def test_canonical_layout_nix_per_family(set_name, canvas, sizes, rects):
    layout = set_builder.set_entry(set_name)["display_layout"]
    text = nix_layout.canonical_layout_nix(layout)
    info = nix_layout.inspect_layout_text(text, layout)

    assert info["valid"] is True
    assert info["canvas"] == canvas
    assert info["sizes"] == sizes
    assert info["rects"] == rects
    if len(sizes) >= 2:
        assert text.index("ctrl://VPMU/display?id=0") < text.index(
            "ctrl://VPMU/display?id=1"
        )


DB_LAYOUT_PINS = {
    "mmr_300": [{"width": 1280, "height": 320}],
    "ccr_117": [{"width": 1280, "height": 320}],
    "afmr_100": [{"width": 1280, "height": 320}],
    "fh2_11": [{"width": 1280, "height": 390}, {"width": 480, "height": 800}],
    "whirltc_070": [{"width": 1280, "height": 390}],
    "totanr_0992": [{"width": 1920, "height": 445}],
    "houdini_211025": [
        {"width": 1368, "height": 768},
        {"width": 640, "height": 480},
    ],
    "hotwheels_211024": [{"width": 1368, "height": 768}],
    "evildead_261030": [{"width": 1280, "height": 720}],
    "acnc_1105": [{"width": 1368, "height": 768}],
    "rickmorty_230322": [{"width": 1368, "height": 768}],
    "scooby_260930": [
        {"width": 1280, "height": 720},
        {"width": 540, "height": 960},
    ],
    "pulpf_102": [],
}


@pytest.mark.parametrize("set_name,expected", sorted(DB_LAYOUT_PINS.items()))
def test_sets_db_display_layout_pins(set_name, expected):
    assert set_builder.set_entry(set_name)["display_layout"] == expected


def test_panel_fit_for_two_display_scooby():
    layout = set_builder.set_entry("scooby_260930")["display_layout"]
    panel = (1920, 720)
    rects = nix_layout.layout_rects(layout, panel)
    text = nix_layout.canonical_layout_nix(layout, panel)

    info = nix_layout.inspect_layout_text(text, layout, panel)
    assert info["valid"] is True
    assert len(rects) == 2
    for rx, ry, rw, rh in rects:
        assert rx >= 0 and ry >= 0
        assert rx + rw <= panel[0] and ry + rh <= panel[1]
    assert rects[1][1] == rects[0][1] + rects[0][3]
    for disp, (_rx, _ry, rw, rh) in zip(layout, rects):
        native_aspect = disp["width"] / disp["height"]
        rect_aspect = rw / rh
        assert abs(rect_aspect - native_aspect) <= 0.01


def test_spike2_canonical_nix_regression_pins(tmp_path):
    expected_native = (
        "# ScoreView layout for the Stern Spike LCD (1360x768)\n\n"
        "- ScoreView\n"
        "\tWidth: 1360\n"
        "\tHeight: 768\n"
        "\tFit: Contain\n\n"
        "\tVisuals:\n"
        "\t\t- Screen:\n"
        "\t\t\tRect: [0,0,1360,768]\n"
        "\t\t\tStyle: LCD\n"
        "\t\t\tSize: [1360, 768]\n"
        "\t\t\tSrc: ctrl://VPMU/display?id=0\n"
    )
    expected_panel = (
        "# ScoreView layout for the Stern Spike LCD (1360x768)\n\n"
        "- ScoreView\n"
        "\tWidth: 1920\n"
        "\tHeight: 720\n"
        "\tFit: Contain\n\n"
        "\tVisuals:\n"
        "\t\t- Screen:\n"
        "\t\t\tRect: [322,0,1275,720]\n"
        "\t\t\tStyle: LCD\n"
        "\t\t\tSize: [1360, 768]\n"
        "\t\t\tSrc: ctrl://VPMU/display?id=0\n"
    )
    assert nix_layout.canonical_nix() == expected_native
    assert nix_layout.canonical_nix(panel=(1920, 720)) == expected_panel

    vpx = tmp_path / "Spike2.vpx"
    vpx.write_bytes(b"vpx")
    res = nix_layout.ensure_spike2_nix(vpx)
    assert res["ok"] is True
    assert vpx.with_suffix(".nix").read_bytes() == nix_layout.CANONICAL_NIX.encode(
        "utf-8"
    )


def test_ensure_layout_nix_create_and_idempotent(tmp_path):
    layout = set_builder.set_entry("fh2_11")["display_layout"]
    vpx = tmp_path / "FunHouse 2.0.vpx"
    vpx.write_bytes(b"vpx")
    nix = vpx.with_suffix(".nix")

    res1 = nix_layout.ensure_layout_nix(vpx, layout)
    assert res1["ok"] is True
    assert res1["changed"] is True
    assert res1["action"] == "created"
    assert nix_layout.inspect_layout(nix, layout)["valid"] is True
    first_bytes = nix.read_bytes()

    res2 = nix_layout.ensure_layout_nix(vpx, layout)
    assert res2["ok"] is True
    assert res2["changed"] is False
    assert res2["action"] == "ok"
    assert nix.read_bytes() == first_bytes


def test_ensure_layout_nix_merges_and_backs_up(tmp_path):
    layout = set_builder.set_entry("fh2_11")["display_layout"]
    vpx = tmp_path / "FunHouse 2.0.vpx"
    vpx.write_bytes(b"vpx")
    nix = vpx.with_suffix(".nix")
    original = (
        "- Backglass\n"
        "\tWidth: 1920\n"
        "\tHeight: 1080\n\n"
        "- ScoreView\n"
        "\tWidth: 1360\n"
        "\tHeight: 768\n"
        "\tFit: Contain\n"
        "\tVisuals:\n"
        "\t\t- Image:\n"
        "\t\t\tSrc: frame.png\n"
        "\t\t- Screen:\n"
        "\t\t\tRect: [0,0,999,999]\n"
        "\t\t\tStyle: LCD\n"
        "\t\t\tSize: [999, 999]\n"
        "\t\t\tSrc: ctrl://VPMU/display?id=0\n"
        "\t\t- Screen:\n"
        "\t\t\tRect: [0,0,100,100]\n"
        "\t\t\tStyle: LCD\n"
        "\t\t\tSize: [100, 100]\n"
        "\t\t\tSrc: ctrl://VPMU/display?id=9\n"
    )
    nix.write_text(original, encoding="utf-8")

    res = nix_layout.ensure_layout_nix(vpx, layout)
    assert res["ok"] is True
    assert res["changed"] is True
    assert res["action"] == "merged"
    backups = list(tmp_path.glob("*.before-vpmu-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original

    merged = nix.read_text(encoding="utf-8")
    assert "- Backglass" in merged
    assert "frame.png" in merged
    assert "id=9" not in merged
    assert nix_layout.inspect_layout(nix, layout)["valid"] is True

    res2 = nix_layout.ensure_layout_nix(vpx, layout)
    assert res2["ok"] is True
    assert res2["action"] == "ok"


def test_ensure_layout_nix_empty_layout_is_noop(tmp_path):
    vpx = tmp_path / "Pulp Fiction.vpx"
    vpx.write_bytes(b"vpx")

    res = nix_layout.ensure_layout_nix(vpx, [])
    assert res["ok"] is True
    assert res["changed"] is False
    assert res["action"] == "none"
    assert not vpx.with_suffix(".nix").exists()
