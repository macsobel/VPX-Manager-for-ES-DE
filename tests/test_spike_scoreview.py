"""Tests for Stern Spike 2 ScoreView support:

1. Automatic ``<table>.nix`` sidecar creation, validation, and
   non-destructive merging (1360x768 + ``ctrl://VPMU/display?id=0``).
2. Global ``[ScoreView]`` assignment in ``VPinballX.ini`` from the
   Cabinet Display Profile's DMD role (windowed, only while VPX is
   closed, deferred when VPX is running).
3. ``[ScoreView]`` ``Priority.*`` renderer-priority audit check.
"""

import zipfile
from pathlib import Path

import pytest

from backend.services import spike_service, vpmu_setup
from backend.services.spike import nix_layout


def _make_home(tmp_path: Path, ini_extra: str = ""):
    home = tmp_path / "home"
    user_dir = home / ".local" / "share" / "VPinballX" / "10.9"
    user_dir.mkdir(parents=True)
    ini_path = user_dir / "VPinballX.ini"
    ini_path.write_text(
        "[Plugin.PinMAME]\nPinMAMEPath = /somewhere\n\n"
        "[ScoreView]\n"
        "ScoreViewOutput =\n"
        "ScoreViewDisplay =\n"
        "ScoreViewFullScreen =\n"
        "ScoreViewWndX =\n"
        "ScoreViewWndY =\n"
        "ScoreViewWidth =\n"
        "ScoreViewHeight =\n"
        "Priority.PUP =\n"
        "Priority.Nixie =\n"
        "Priority.B2S =\n"
        + ini_extra,
        encoding="utf-8",
    )
    support = tmp_path / "support"
    overrides = {
        "home": home,
        "os_name": "Linux",
        "support_dir": support,
    }
    return user_dir, ini_path, support, overrides


def _make_wired_spike2_table(tmp_path: Path, name: str = "Star Wars LE"):
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    vpx = folder / f"{name}.vpx"
    vpx.write_bytes(b"synthetic vpx")
    (folder / f"{name}.vbs").write_text(
        'Const cGameName = "swars_131h"\n'
        'LoadVPMALT "", "spike2.vbs", 3.61\n',
        encoding="utf-8",
    )
    roms = folder / "pinmame" / "roms"
    roms.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(roms / "swars_131h.zip", "w") as zf:
        zf.writestr("games/star_wars_le/game", b"x")
        zf.writestr("usr/local/spike/VERSION.txt", "1.31.0\n")
    return folder, vpx


# ── Part 1: .nix sidecar builder, validator, and merger ─────────────


def test_ensure_spike2_nix_creates_valid_file_and_is_idempotent(tmp_path):
    vpx = tmp_path / "Star Wars LE.vpx"
    vpx.write_bytes(b"vpx")

    res = nix_layout.ensure_spike2_nix(vpx)
    assert res["ok"] is True
    assert res["changed"] is True
    assert res["action"] == "created"
    assert res["backup"] is None

    nix = vpx.with_suffix(".nix")
    assert nix.is_file()
    info = nix_layout.inspect_nix(nix)
    assert info["exists"] is True
    assert info["valid"] is True
    assert info["size"] == (1360, 768)

    # Second run is a clean no-op with no backup created.
    res2 = nix_layout.ensure_spike2_nix(vpx)
    assert res2["ok"] is True
    assert res2["changed"] is False
    assert res2["action"] == "ok"
    assert not list(tmp_path.glob("*.before-vpmu-*"))


def test_nix_rejects_16_9_aspect_and_repairs_in_place_with_backup(tmp_path):
    vpx = tmp_path / "Deadpool.vpx"
    vpx.write_bytes(b"vpx")
    nix = vpx.with_suffix(".nix")
    original = (
        "# User custom layout\n"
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
        "\t\t\tRect: [0,0,1360,768]\n"
        "\t\t\tStyle: LCD\n"
        "\t\t\tSize: [16, 9]\n"
        "\t\t\tSrc: ctrl://VPMU/display?id=0\n"
    )
    nix.write_text(original, encoding="utf-8")

    before = nix_layout.inspect_nix(nix)
    assert before["valid"] is False
    assert before["reason"] == "wrong_size"

    res = nix_layout.ensure_spike2_nix(vpx)
    assert res["ok"] is True
    assert res["changed"] is True
    assert res["action"] == "merged"
    assert res["backup"] is not None
    assert Path(res["backup"]).read_text(encoding="utf-8") == original

    updated = nix.read_text(encoding="utf-8")
    assert nix_layout.inspect_nix_text(updated)["valid"] is True
    # Preserved user's Backglass section and Image visual untouched:
    assert "- Backglass" in updated
    assert "Src: frame.png" in updated
    assert "Size: [1360, 768]" in updated
    assert "Size: [16, 9]" not in updated


def test_nix_merges_when_scoreview_missing_or_has_other_visuals(tmp_path):
    # Case A: only a non-ScoreView section exists
    vpx_a = tmp_path / "A.vpx"
    vpx_a.write_bytes(b"vpx")
    nix_a = vpx_a.with_suffix(".nix")
    nix_a.write_text("- Backglass\n\tWidth: 1920\n", encoding="utf-8")

    res_a = nix_layout.ensure_spike2_nix(vpx_a)
    assert res_a["ok"] and res_a["action"] == "merged"
    text_a = nix_a.read_text(encoding="utf-8")
    assert "- Backglass" in text_a
    assert nix_layout.inspect_nix_text(text_a)["valid"] is True

    # Case B: ScoreView exists with an unrelated visual (no VPMU Src)
    vpx_b = tmp_path / "B.vpx"
    vpx_b.write_bytes(b"vpx")
    nix_b = vpx_b.with_suffix(".nix")
    nix_b.write_text(
        "- ScoreView\n"
        "\tWidth: 1360\n"
        "\tHeight: 768\n"
        "\tVisuals:\n"
        "\t\t- Image:\n"
        "\t\t\tSrc: bezel.png\n",
        encoding="utf-8",
    )
    res_b = nix_layout.ensure_spike2_nix(vpx_b)
    assert res_b["ok"] and res_b["action"] == "merged"
    text_b = nix_b.read_text(encoding="utf-8")
    assert "Src: bezel.png" in text_b
    assert nix_layout.inspect_nix_text(text_b)["valid"] is True


# ── Part 1b: monitor-aware centering ────────────────────────────────

PANEL = (1920, 720)

LEGACY_NIX = (
    "# godzilla_le LCD, drawn by VPMU\n\n"
    "- ScoreView\n"
    "\tWidth: 1360\n"
    "\tHeight: 768\n"
    "\tFit: Contain\n\n"
    "\tVisuals:\n"
    "\t\t- Screen:\n"
    "\t\t\tSrc: ctrl://VPMU/display?id=0\n"
    "\t\t\tRect: [0,0,1360,768]\n"
    "\t\t\tStyle: LCD\n"
    "\t\t\tSize: [1360, 768]\n"
)


def test_fitted_rect_and_centered_offset_math():
    assert nix_layout.fitted_rect(None) == (0, 0, 1360, 768)
    assert nix_layout.fitted_rect((1920, 720)) == (322, 0, 1275, 720)
    assert nix_layout.fitted_rect((1920, 1080)) == (4, 0, 1912, 1080)
    assert nix_layout.fitted_rect((1280, 720)) == (2, 0, 1275, 720)
    assert nix_layout.fitted_rect((1280, 400)) == (286, 0, 708, 400)
    assert nix_layout.fitted_rect((1280, 1024)) == (0, 150, 1280, 723)
    assert nix_layout.fitted_rect((3840, 2160)) == (7, 0, 3825, 2160)
    assert nix_layout.centered_offset((1920, 720)) == (322, 0)
    assert nix_layout.centered_offset((1280, 1024)) == (0, 150)


def test_ensure_with_panel_creates_centered_layout(tmp_path):
    vpx = tmp_path / "Godzilla.vpx"
    vpx.write_bytes(b"vpx")

    res = nix_layout.ensure_spike2_nix(vpx, panel=PANEL)
    assert res["ok"] is True and res["action"] == "created"

    nix = vpx.with_suffix(".nix")
    text = nix.read_text(encoding="utf-8")
    assert "\tWidth: 1920\n" in text
    assert "\tHeight: 720\n" in text
    assert "Rect: [322,0,1275,720]" in text
    assert "Size: [1360, 768]" in text

    info = nix_layout.inspect_nix(nix, panel=PANEL)
    assert info["valid"] is True
    assert info["rect"] == (322, 0, 1275, 720)
    assert info["canvas"] == (1920, 720)

    res2 = nix_layout.ensure_spike2_nix(vpx, panel=PANEL)
    assert res2["changed"] is False and res2["action"] == "ok"


@pytest.mark.parametrize(
    "panel,expected_rect",
    [
        ((1920, 720), (322, 0, 1275, 720)),
        ((1920, 1080), (4, 0, 1912, 1080)),
        ((1280, 720), (2, 0, 1275, 720)),
        ((1280, 400), (286, 0, 708, 400)),
        ((1280, 1024), (0, 150, 1280, 723)),
        ((3840, 2160), (7, 0, 3825, 2160)),
    ],
)
def test_ensure_scales_and_centers_across_dmd_sizes(tmp_path, panel, expected_rect):
    vpx = tmp_path / "Godzilla.vpx"
    vpx.write_bytes(b"vpx")

    res = nix_layout.ensure_spike2_nix(vpx, panel=panel)
    assert res["ok"] is True and res["action"] == "created"

    info = nix_layout.inspect_nix(vpx.with_suffix(".nix"), panel=panel)
    assert info["valid"] is True
    assert info["canvas"] == panel
    assert info["rect"] == expected_rect
    assert info["size"] == (1360, 768)
    # Rect must stay strictly inside the panel canvas.
    rx, ry, rw, rh = info["rect"]
    assert rx >= 0 and ry >= 0
    assert rx + rw <= panel[0] and ry + rh <= panel[1]

    res2 = nix_layout.ensure_spike2_nix(vpx, panel=panel)
    assert res2["changed"] is False and res2["action"] == "ok"


def test_legacy_layout_is_repaired_for_the_panel(tmp_path):
    vpx = tmp_path / "Godzilla.vpx"
    vpx.write_bytes(b"vpx")
    nix = vpx.with_suffix(".nix")
    nix.write_text(LEGACY_NIX, encoding="utf-8")

    # Still valid under the historical no-panel rules…
    assert nix_layout.inspect_nix(nix)["valid"] is True
    # …but flagged once the panel is known.
    flagged = nix_layout.inspect_nix(nix, panel=PANEL)
    assert flagged["valid"] is False
    assert flagged["reason"] == "wrong_canvas"

    res = nix_layout.ensure_spike2_nix(vpx, panel=PANEL)
    assert res["ok"] is True and res["action"] == "merged"
    assert Path(res["backup"]).read_text(encoding="utf-8") == LEGACY_NIX

    updated = nix.read_text(encoding="utf-8")
    assert nix_layout.inspect_nix_text(updated, panel=PANEL)["valid"] is True
    assert "Rect: [322,0,1275,720]" in updated
    # The pack's own header comment survives the repair.
    assert "# godzilla_le LCD, drawn by VPMU" in updated


def test_rect_off_center_and_out_of_bounds_are_flagged():
    def nix_with_rect(rect, canvas=(1920, 1080)):
        return (
            "- ScoreView\n"
            f"\tWidth: {canvas[0]}\n"
            f"\tHeight: {canvas[1]}\n"
            "\tFit: Contain\n"
            "\tVisuals:\n"
            "\t\t- Screen:\n"
            f"\t\t\tRect: [{rect[0]},{rect[1]},{rect[2]},{rect[3]}]\n"
            "\t\t\tStyle: LCD\n"
            "\t\t\tSize: [1360, 768]\n"
            "\t\t\tSrc: ctrl://VPMU/display?id=0\n"
        )

    panel = (1920, 1080)
    wrong_size = nix_layout.inspect_nix_text(
        nix_with_rect((280, 156, 1360, 768)), panel=panel
    )
    assert wrong_size["valid"] is False
    assert wrong_size["reason"] == "rect_wrong_size"

    off_center = nix_layout.inspect_nix_text(
        nix_with_rect((0, 0, 1912, 1080)), panel=panel
    )
    assert off_center["valid"] is False
    assert off_center["reason"] == "rect_not_centered"

    out = nix_layout.inspect_nix_text(
        nix_with_rect((20, 0, 1912, 1080)), panel=panel
    )
    assert out["valid"] is False
    assert out["reason"] == "rect_out_of_bounds"

    centered = nix_layout.inspect_nix_text(
        nix_with_rect((4, 0, 1912, 1080)), panel=panel
    )
    assert centered["valid"] is True


def test_scoreview_panel_size_resolution_order(tmp_path):
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)

    # (1) The display profile wins.
    displays = [
        {"role": "DMD", "name": "DMD", "width": 960, "height": 360,
         "scale_factor": 2.0},
    ]
    assert vpmu_setup.scoreview_panel_size(
        displays=displays, **overrides
    ) == (1920, 720)

    # (2) The ini's saved ScoreView geometry is the fallback.
    vpmu_setup.ini_set(ini_path, "ScoreView", "ScoreViewWidth", "1920")
    vpmu_setup.ini_set(ini_path, "ScoreView", "ScoreViewHeight", "720")
    assert vpmu_setup.scoreview_panel_size(
        displays=[], **overrides
    ) == (1920, 720)

    # (3) Neither -> None (content-sized canvas, historical behavior).
    vpmu_setup.ini_set(ini_path, "ScoreView", "ScoreViewWidth", "")
    assert vpmu_setup.scoreview_panel_size(displays=[], **overrides) is None


# ── Part 2: [ScoreView] ini sync from Cabinet Display Profile ───────


def test_sync_scoreview_ini_writes_windowed_dmd_geometry_and_is_idempotent(
    tmp_path, monkeypatch
):
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)

    displays = [
        {"role": "Playfield", "name": "LG OLED", "x": 0, "y": 0, "width": 3840, "height": 2160, "scale_factor": 1.0},
        {"role": "Backglass", "name": "Dell BG", "x": 3840, "y": 0, "width": 1920, "height": 1080, "scale_factor": 1.0},
        {"role": "DMD", "name": "DMD Monitor", "x": -1280, "y": 0, "width": 640, "height": 360, "scale_factor": 2.0},
    ]

    res = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res["status"] == "updated"
    assert res["changed"] is True
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewOutput") == "1"
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewFullScreen") == "0"
    # ScoreViewDisplay belongs to VPX and is never written by the sync
    # (the fixture ini leaves it blank, and blank it stays).
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewDisplay") == ""
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewWndX") == "0"
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewWndY") == "0"
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewWidth") == "1280"
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewHeight") == "720"
    backups = list(ini_path.parent.glob("VPinballX.ini.before-vpmu-*"))
    assert len(backups) == 1

    # Second call sees identical values -> no write, no extra backup.
    res2 = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res2["status"] == "unchanged"
    assert res2["changed"] is False
    assert len(list(ini_path.parent.glob("VPinballX.ini.before-vpmu-*"))) == 1


def test_sync_scoreview_ini_defers_while_vpx_running_and_repairs_when_closed(
    tmp_path, monkeypatch
):
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    displays = [
        {"role": "DMD_FullDMD", "name": "FullDMD", "x": 0, "y": 0, "width": 1280, "height": 720, "scale_factor": 1.0},
    ]
    before_bytes = ini_path.read_bytes()

    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)
    res = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res["status"] == "deferred"
    assert res["deferred"] is True
    assert ini_path.read_bytes() == before_bytes

    readiness_while_open = vpmu_setup.check_readiness(
        repair=False, displays=displays, **overrides
    )
    assert readiness_while_open["scoreview_pending"] is True

    # Once VPX closes, check_readiness(repair=True) applies [ScoreView].
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)
    readiness_after = vpmu_setup.check_readiness(
        repair=True, displays=displays, **overrides
    )
    assert "scoreview" in readiness_after["repaired"]
    assert readiness_after["scoreview_pending"] is False
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewOutput") == "1"
    # Geometry was applied; the display key was not (VPX owns it).
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewDisplay") == ""


def test_sync_scoreview_ini_preserves_vpx_suffixed_display(tmp_path, monkeypatch):
    """Regression (Dec 16, 2026): the sync wrote ScoreViewDisplay as the
    bare profile name ("HDMI"); VPX only matches its own "name [x, y]"
    form, fell back to the primary display, and the bare-vs-suffixed
    mismatch made every later sync rewrite it again. The sync must
    leave VPX's value byte-identical and sync geometry only."""
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)
    vpmu_setup.ini_set(
        ini_path, "ScoreView", "ScoreViewDisplay", "HDMI [-255, -720]"
    )
    displays = [
        {"role": "DMD", "name": "HDMI", "x": 3360, "y": 0,
         "width": 1920, "height": 720, "scale_factor": 1.0},
    ]

    res = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res["changed"] is True  # geometry was blank, now synced
    assert "display_note" not in res
    assert (
        vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewDisplay")
        == "HDMI [-255, -720]"
    )
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewWidth") == "1920"
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewHeight") == "720"

    # The rewrite loop is over: a second sync changes nothing and
    # makes no further backup.
    assert len(list(ini_path.parent.glob("VPinballX.ini.before-vpmu-*"))) == 1
    res2 = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res2["status"] == "unchanged"
    assert len(list(ini_path.parent.glob("VPinballX.ini.before-vpmu-*"))) == 1


def test_sync_scoreview_ini_display_only_difference_is_not_a_rewrite(
    tmp_path, monkeypatch
):
    """Geometry already correct + VPX's suffixed display in place:
    the sync must be a complete no-op (this was the endless-rewrite
    case — bare 'HDMI' never equals 'HDMI [-255, -720]')."""
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)
    for key, val in (
        ("ScoreViewOutput", "1"),
        ("ScoreViewFullScreen", "0"),
        ("ScoreViewDisplay", "HDMI [-255, -720]"),
        ("ScoreViewWndX", "0"),
        ("ScoreViewWndY", "0"),
        ("ScoreViewWidth", "1920"),
        ("ScoreViewHeight", "720"),
    ):
        vpmu_setup.ini_set(ini_path, "ScoreView", key, val)
    displays = [
        {"role": "DMD", "name": "HDMI", "x": 3360, "y": 0,
         "width": 1920, "height": 720, "scale_factor": 1.0},
    ]
    before = ini_path.read_bytes()

    res = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res["status"] == "unchanged"
    assert ini_path.read_bytes() == before
    assert not list(ini_path.parent.glob("VPinballX.ini.before-vpmu-*"))


def test_sync_scoreview_ini_mismatched_display_left_alone_and_noted(
    tmp_path, monkeypatch
):
    """The ini points ScoreView at a different monitor than the
    profile's DMD: per the agreed fix, the sync still does NOT write
    the display key (a bare name would not move it anyway) — it syncs
    geometry and surfaces a display_note instead."""
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)
    vpmu_setup.ini_set(
        ini_path, "ScoreView", "ScoreViewDisplay", "OTHER [-1, -2]"
    )
    displays = [
        {"role": "DMD", "name": "HDMI", "x": 3360, "y": 0,
         "width": 1920, "height": 720, "scale_factor": 1.0},
    ]

    res = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res["changed"] is True
    assert "OTHER" in res["display_note"] and "HDMI" in res["display_note"]
    assert (
        vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewDisplay")
        == "OTHER [-1, -2]"
    )
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "ScoreViewWidth") == "1920"


def test_sync_scoreview_ini_skips_when_no_dmd_role(tmp_path, monkeypatch):
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)
    displays = [
        {"role": "Playfield", "name": "Main", "x": 0, "y": 0, "width": 1920, "height": 1080},
    ]
    res = vpmu_setup.sync_scoreview_ini(displays=displays, **overrides)
    assert res["status"] == "skipped"
    assert res["reason"] == "no_dmd_display"


# ── Part 3: Renderer-priority check & pipeline/audit integration ────


def test_check_scoreview_priority_cases(tmp_path):
    ini = tmp_path / "VPinballX.ini"

    # Unset / blank defaults -> OK
    ini.write_text("[ScoreView]\nPriority.PUP =\nPriority.Nixie =\nPriority.B2S =\n")
    assert vpmu_setup.check_scoreview_priority(ini)["ok"] is True

    # VPX's default priority is 0 (enabled) -> OK
    ini.write_text("[ScoreView]\nPriority.Nixie = 0\n")
    assert vpmu_setup.check_scoreview_priority(ini)["ok"] is True

    # Nixie explicitly disabled (< 0 in VPX) -> flagged
    ini.write_text("[ScoreView]\nPriority.Nixie = -1\n")
    res = vpmu_setup.check_scoreview_priority(ini)
    assert res["ok"] is False
    assert "Priority.Nixie" in res["message"]

    # B2S outranks Nixie (including when Nixie is at default 0) -> flagged
    ini.write_text("[ScoreView]\nPriority.Nixie = 0\nPriority.B2S = 2\n")
    res = vpmu_setup.check_scoreview_priority(ini)
    assert res["ok"] is False
    assert "B2S" in res["message"]

    # Nixie wins -> OK
    ini.write_text("[ScoreView]\nPriority.Nixie = 5\nPriority.B2S = 2\nPriority.PUP = 1\n")
    assert vpmu_setup.check_scoreview_priority(ini)["ok"] is True


def test_fix_scoreview_priority_cases(tmp_path, monkeypatch):
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: False)

    # Disabled Nixie (-1) -> raised to 0 with backup
    vpmu_setup.ini_set(ini_path, "ScoreView", "Priority.Nixie", "-1")
    res = vpmu_setup.fix_scoreview_priority(**overrides)
    assert res["success"] is True and res["changed"] is True
    assert res["value"] == 0
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "Priority.Nixie") == "0"
    assert vpmu_setup.check_scoreview_priority(ini_path)["ok"] is True

    # Already OK -> no-op
    res_noop = vpmu_setup.fix_scoreview_priority(**overrides)
    assert res_noop["success"] is True and res_noop["changed"] is False

    # B2S outranking Nixie -> raised to B2S + 1 while keeping B2S untouched
    vpmu_setup.ini_set(ini_path, "ScoreView", "Priority.B2S", "5")
    res2 = vpmu_setup.fix_scoreview_priority(**overrides)
    assert res2["success"] is True and res2["changed"] is True
    assert res2["value"] == 6
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "Priority.Nixie") == "6"
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "Priority.B2S") == "5"
    assert vpmu_setup.check_scoreview_priority(ini_path)["ok"] is True

    # Refuses when VPX is running
    vpmu_setup.ini_set(ini_path, "ScoreView", "Priority.Nixie", "-1")
    monkeypatch.setattr(vpmu_setup, "vpx_running", lambda: True)
    res_running = vpmu_setup.fix_scoreview_priority(**overrides)
    assert res_running["success"] is False
    assert "running" in res_running["error"].lower()
    assert vpmu_setup.ini_get(ini_path, "ScoreView", "Priority.Nixie") == "-1"


def test_pipeline_writes_nix_for_spike2_and_skips_cgc(tmp_path, monkeypatch):
    # Wired Spike 2 table gets a .nix sidecar automatically.
    folder, vpx = _make_wired_spike2_table(tmp_path)
    monkeypatch.setattr(
        spike_service,
        "_check_readiness",
        lambda: {"ready": True, "missing": [], "message": ""},
    )

    res = spike_service.run_spike_pipeline(folder)
    assert res["success"] is True, res["error"]
    nix = vpx.with_suffix(".nix")
    assert nix.is_file()
    assert nix_layout.inspect_nix(nix)["valid"] is True

    # CGC table (cgc.vbs) should NOT get a 1360x768 Spike 2 .nix.
    cgc_folder = tmp_path / "Pulp Fiction"
    cgc_folder.mkdir()
    cgc_vpx = cgc_folder / "Pulp Fiction.vpx"
    cgc_vpx.write_bytes(b"vpx")
    (cgc_folder / "Pulp Fiction.vbs").write_text(
        'Const cGameName = "pulpf_102"\nLoadVPMALT "", "cgc.vbs", 3.61\n',
        encoding="utf-8",
    )
    cgc_roms = cgc_folder / "pinmame" / "roms"
    cgc_roms.mkdir(parents=True)
    with zipfile.ZipFile(cgc_roms / "pulpf_102.zip", "w") as zf:
        zf.writestr("games/pulpf/game", b"x")
        zf.writestr("usr/local/spike/VERSION.txt", "1.02\n")

    cgc_res = spike_service.run_spike_pipeline(cgc_folder)
    assert cgc_res["success"] is True, cgc_res["error"]
    assert not cgc_vpx.with_suffix(".nix").exists()


def test_audit_library_auto_creates_nix_and_flags_priority_conflict(tmp_path):
    _user_dir, ini_path, _support, overrides = _make_home(tmp_path)
    vpmu_setup.ini_set(ini_path, "ScoreView", "Priority.B2S", "5")
    vpmu_setup.ini_set(ini_path, "ScoreView", "Priority.Nixie", "1")

    folder, vpx = _make_wired_spike2_table(tmp_path)
    assert not vpx.with_suffix(".nix").exists()

    audit = vpmu_setup.audit_library(
        [{"id": 42, "name": "Star Wars LE", "folder_path": str(folder)}],
        **overrides,
    )
    # Audit created the missing .nix automatically...
    assert vpx.with_suffix(".nix").is_file()
    assert nix_layout.inspect_nix(vpx.with_suffix(".nix"))["valid"] is True
    # ...and flagged the Priority.B2S > Priority.Nixie conflict on the table.
    row = audit["tables"][0]
    assert row["nix"]["valid"] is True
    assert row["scoreview_priority"]["ok"] is False
    assert any("B2S" in gap and "Nixie" in gap for gap in row["gaps"])
