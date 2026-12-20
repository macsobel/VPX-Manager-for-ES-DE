"""Tests for Backglass Companion name-first display resolution and standby behavior."""

import sys
import types


def _import_companion():
    """Import backglass_companion even in environments without pygame installed."""
    if "pygame" not in sys.modules:
        sys.modules["pygame"] = types.ModuleType("pygame")
    from backend.services.backglass import backglass_companion

    return backglass_companion


def test_parse_screen_size():
    mod = _import_companion()
    assert mod.parse_screen_size("1920x1080") == (1920, 1080)
    assert mod.parse_screen_size(" 3840 X 2160 ") == (3840, 2160)
    assert mod.parse_screen_size("") is None
    assert mod.parse_screen_size(None) is None
    assert mod.parse_screen_size("invalid") is None
    assert mod.parse_screen_size("0x1080") is None


def test_matches_by_name_when_macos_swaps_indices():
    mod = _import_companion()
    # macOS swapped index 1 (HDMI) and index 2 (FUERAN4K1080)
    displays = [
        {"index": 0, "name": "LG ULTRAGEAR", "width": 1440, "height": 2560},
        {"index": 1, "name": "HDMI", "width": 1920, "height": 720},
        {"index": 2, "name": "FUERAN4K1080", "width": 1920, "height": 1080},
    ]
    idx, _ = mod.resolve_target_display(
        displays,
        target_name="FUERAN4K1080",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx == 2


def test_matches_by_name_after_user_changes_resolution():
    mod = _import_companion()
    # User changed FUERAN4K1080 from 1920x1080 to 3840x2160, and indices swapped
    displays = [
        {"index": 0, "name": "LG ULTRAGEAR", "width": 1440, "height": 2560},
        {"index": 1, "name": "HDMI", "width": 1920, "height": 720},
        {"index": 2, "name": "FUERAN4K1080", "width": 3840, "height": 2160},
    ]
    idx, _ = mod.resolve_target_display(
        displays,
        target_name="FUERAN4K1080",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx == 2


def test_matches_by_name_when_other_monitor_unplugged():
    mod = _import_companion()
    # DMD (HDMI) unplugged; only Playfield + Backglass remain
    displays = [
        {"index": 0, "name": "LG ULTRAGEAR", "width": 1440, "height": 2560},
        {"index": 1, "name": "FUERAN4K1080", "width": 1920, "height": 1080},
    ]
    idx, _ = mod.resolve_target_display(
        displays,
        target_name="FUERAN4K1080",
        target_size=(1920, 1080),
        fallback_index=2,
    )
    assert idx == 1


def test_enters_standby_when_backglass_monitor_unplugged_with_other_secondary_present():
    mod = _import_companion()
    # Backglass (FUERAN4K1080) unplugged; only Playfield + DMD (HDMI) remain
    displays = [
        {"index": 0, "name": "LG ULTRAGEAR", "width": 1440, "height": 2560},
        {"index": 1, "name": "HDMI", "width": 1920, "height": 720},
    ]
    idx, reason = mod.resolve_target_display(
        displays,
        target_name="FUERAN4K1080",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx is None
    assert "standby" in reason.lower()


def test_enters_standby_on_single_monitor():
    mod = _import_companion()
    displays = [
        {"index": 0, "name": "LG ULTRAGEAR", "width": 1440, "height": 2560},
    ]
    idx, reason = mod.resolve_target_display(
        displays,
        target_name="FUERAN4K1080",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx is None
    assert "standby" in reason.lower()


def test_duplicate_names_tiebreak_by_resolution():
    mod = _import_companion()
    displays = [
        {"index": 0, "name": "LG ULTRAGEAR", "width": 1440, "height": 2560},
        {"index": 1, "name": "HDMI", "width": 1920, "height": 720},
        {"index": 2, "name": "HDMI", "width": 1920, "height": 1080},
    ]
    idx, _ = mod.resolve_target_display(
        displays,
        target_name="HDMI",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx == 2


def test_duplicate_names_with_macos_suffix_match():
    mod = _import_companion()
    displays = [
        {"index": 0, "name": "LG ULTRAGEAR", "width": 1440, "height": 2560},
        {"index": 1, "name": "HDMI (1)", "width": 1920, "height": 720},
        {"index": 2, "name": "HDMI (2)", "width": 1920, "height": 1080},
    ]
    idx, _ = mod.resolve_target_display(
        displays,
        target_name="HDMI",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx == 2


def test_fallback_to_resolution_when_sdl_names_unavailable():
    mod = _import_companion()
    displays = [
        {"index": 0, "name": None, "width": 1440, "height": 2560},
        {"index": 1, "name": None, "width": 1920, "height": 720},
        {"index": 2, "name": None, "width": 1920, "height": 1080},
    ]
    idx, _ = mod.resolve_target_display(
        displays,
        target_name="FUERAN4K1080",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx == 2


def test_numeric_sdl2_names_fall_back_to_resolution_not_standby():
    mod = _import_companion()
    # SDL2 2.28 on macOS returns '0', '1', '2' instead of real monitor names
    displays = [
        {"index": 0, "name": "0", "width": 1440, "height": 2560},
        {"index": 1, "name": "1", "width": 1920, "height": 720},
        {"index": 2, "name": "2", "width": 1920, "height": 1080},
    ]
    idx, _ = mod.resolve_target_display(
        displays,
        target_name="FUERAN4K1080",
        target_size=(1920, 1080),
        fallback_index=1,
    )
    assert idx == 2


def test_fallback_out_of_range_enters_standby():
    mod = _import_companion()
    displays = [
        {"index": 0, "name": None, "width": 1440, "height": 2560},
        {"index": 1, "name": None, "width": 1920, "height": 720},
    ]
    idx, reason = mod.resolve_target_display(
        displays,
        target_name=None,
        target_size=None,
        fallback_index=2,
    )
    assert idx is None
    assert "standby" in reason.lower()
