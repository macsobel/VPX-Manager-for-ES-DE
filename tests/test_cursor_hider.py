"""Tests for the "Hide cursor while playing" toggle (hide_cursor_enabled).

Covers:
  * the AppConfig field default and save/load persistence
  * the Settings API writing the same persisted setting the macOS menu
    item reads (the Focus toggle's sync mechanism: one config value)
  * process detection (ES-DE / VPinballX_BGFX) against fake process lists
  * the watcher state machine with a fake backend and clock: idle
    timing, hide/show balancing, restore when the last app quits, when
    the setting is turned off, and when the watcher stops
  * the CoreGraphics backend being inert off Darwin
"""

import asyncio
from types import SimpleNamespace

import pytest

import backend.core.config as config_module
from backend.core.config import AppConfig, config, load_config, save_config
import backend.services.cursor_hider_service as cursor_service
from backend.services.cursor_hider_service import (
    CoreGraphicsCursor,
    CursorHiderWatcher,
    any_target_app_running,
)


# ── Config ────────────────────────────────────────────────────────────


def test_hide_cursor_defaults_to_disabled():
    # Opt-in like the comparable Focus toggle (esde_focus_enabled).
    assert AppConfig().hide_cursor_enabled is False


def test_hide_cursor_persists_round_trip(tmp_path, monkeypatch):
    cfg_file = tmp_path / "vpx_manager.json"
    monkeypatch.setattr(config_module, "CONFIG_FILE", cfg_file)

    save_config(AppConfig(hide_cursor_enabled=True))
    assert load_config().hide_cursor_enabled is True

    save_config(AppConfig(hide_cursor_enabled=False))
    assert load_config().hide_cursor_enabled is False


# ── Settings API sync (the menu item reads this same config value) ────


def test_settings_update_writes_hide_cursor_setting(tmp_path, monkeypatch):
    import backend.routers.settings as settings_router

    cfg_file = tmp_path / "vpx_manager.json"
    monkeypatch.setattr(config_module, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config, "hide_cursor_enabled", False)

    result = asyncio.run(
        settings_router.update_settings(
            settings_router.SettingsUpdate(hide_cursor_enabled=True)
        )
    )
    assert result["hide_cursor_enabled"] is True
    assert config.hide_cursor_enabled is True
    # Persisted to the config file the tray menu reads at startup.
    assert load_config().hide_cursor_enabled is True

    asyncio.run(
        settings_router.update_settings(
            settings_router.SettingsUpdate(hide_cursor_enabled=False)
        )
    )
    assert config.hide_cursor_enabled is False
    assert load_config().hide_cursor_enabled is False


# ── Process detection ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "names",
    [
        ["ES-DE"],
        ["es-de"],
        ["EmulationStation"],
        ["/Applications/ES-DE.app/Contents/MacOS/ES-DE"],
        ["VPinballX_BGFX"],
        ["/Applications/VPinballX_BGFX.app/Contents/MacOS/VPinballX_BGFX"],
        ["Finder", "VPinballX_BGFX", "Safari"],
    ],
)
def test_detects_esde_and_vpx(names):
    assert any_target_app_running(names) is True


@pytest.mark.parametrize(
    "names",
    [
        [],
        None,
        ["Finder", "Safari"],
        # A path containing ES-DE must not match: only the basename counts.
        ["/Users/aaron/ES-DE/VPX-Manager/.venv/bin/python3"],
        # The manager's own app name is not a target.
        ["VPX Manager for ES-DE"],
        ["launch_vpinball.sh"],
        [""],
    ],
)
def test_ignores_unrelated_processes(names):
    assert any_target_app_running(names) is False


# ── Watcher state machine ─────────────────────────────────────────────


class FakeBackend:
    """Records hide/show calls; pointer position is scriptable."""

    def __init__(self, displays=(1, 2)):
        self.displays = list(displays)
        self.position = (100.0, 200.0)
        self.hide_calls = []
        self.show_calls = []

    def pointer_location(self):
        return self.position

    def active_display_ids(self):
        return list(self.displays)

    def hide_cursor(self, display_id):
        self.hide_calls.append(display_id)

    def show_cursor(self, display_id):
        self.show_calls.append(display_id)


def _make_watcher(monkeypatch, enabled=True):
    monkeypatch.setattr(
        cursor_service, "config", SimpleNamespace(hide_cursor_enabled=enabled)
    )
    backend = FakeBackend()
    state = {"apps": True, "now": 0.0}
    watcher = CursorHiderWatcher(
        apps_running_provider=lambda: state["apps"],
        backend=backend,
        clock=lambda: state["now"],
        # The state machine is a macOS feature; the fake backend
        # stands in for CoreGraphics, so the platform does too.
        os_name="Darwin",
    )
    return watcher, backend, state


def _idle(watcher, state, seconds):
    """Advance the fake clock and poll once."""
    state["now"] += seconds
    watcher._poll_once()


def test_hides_after_15_seconds_still(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)

    watcher._poll_once()  # first sighting starts the idle timer
    _idle(watcher, state, 14.9)
    assert not watcher.cursor_hidden
    assert backend.hide_calls == []

    _idle(watcher, state, 0.2)  # 15.1s still
    assert watcher.cursor_hidden
    # Every active display hidden exactly once.
    assert backend.hide_calls == [1, 2]
    assert backend.show_calls == []

    # Further idle polls must not hide again (balanced calls).
    _idle(watcher, state, 30.0)
    assert backend.hide_calls == [1, 2]


def test_movement_resets_idle_timer(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)

    watcher._poll_once()
    _idle(watcher, state, 10.0)
    backend.position = (300.0, 200.0)  # mouse moved
    watcher._poll_once()
    _idle(watcher, state, 10.0)
    assert not watcher.cursor_hidden

    _idle(watcher, state, 5.1)  # 15.1s since the move
    assert watcher.cursor_hidden


def test_movement_while_hidden_shows_cursor_balanced(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)

    watcher._poll_once()
    _idle(watcher, state, 15.0)
    assert watcher.cursor_hidden

    backend.position = (101.0, 200.0)
    watcher._poll_once()
    assert not watcher.cursor_hidden
    assert backend.show_calls == [1, 2]
    assert backend.hide_calls == backend.show_calls


def test_never_hides_when_no_target_app_running(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)
    state["apps"] = False

    watcher._poll_once()
    _idle(watcher, state, 60.0)
    assert not watcher.cursor_hidden
    assert backend.hide_calls == []


def test_app_quit_while_hidden_restores_cursor(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)

    watcher._poll_once()
    _idle(watcher, state, 15.0)
    assert watcher.cursor_hidden

    state["apps"] = False  # last of ES-DE/VPX quit
    watcher._poll_once()
    assert not watcher.cursor_hidden
    assert backend.show_calls == [1, 2]


def test_disabled_setting_never_hides(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch, enabled=False)

    watcher._poll_once()
    _idle(watcher, state, 60.0)
    assert not watcher.cursor_hidden
    assert backend.hide_calls == []


def test_turning_setting_off_while_hidden_restores_cursor(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)

    watcher._poll_once()
    _idle(watcher, state, 15.0)
    assert watcher.cursor_hidden

    cursor_service.config.hide_cursor_enabled = False
    watcher._poll_once()
    assert not watcher.cursor_hidden
    assert backend.show_calls == [1, 2]


def test_stop_restores_hidden_cursor(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)

    watcher._poll_once()
    _idle(watcher, state, 15.0)
    assert watcher.cursor_hidden

    watcher.stop()
    assert not watcher.cursor_hidden
    assert backend.show_calls == [1, 2]


def test_unknown_pointer_location_never_hides(monkeypatch):
    watcher, backend, state = _make_watcher(monkeypatch)
    backend.position = None  # CoreGraphics read failed

    watcher._poll_once()
    _idle(watcher, state, 60.0)
    assert not watcher.cursor_hidden
    assert backend.hide_calls == []


# ── Polling gates (mega-pass Medium) ──────────────────────────────────
# The watcher used to call the `ps`-backed provider before checking
# anything, forking ps ~4-5x/sec forever — on Linux, and on macOS
# with the feature off. Both gates now sit in front of the provider.


def test_no_process_polling_when_setting_disabled(monkeypatch):
    monkeypatch.setattr(
        cursor_service, "config", SimpleNamespace(hide_cursor_enabled=False)
    )
    calls = []
    watcher = CursorHiderWatcher(
        apps_running_provider=lambda: calls.append(1) or True,
        backend=FakeBackend(),
        clock=lambda: 0.0,
        os_name="Darwin",
    )
    for _ in range(5):
        watcher._poll_once()
    assert calls == []


def test_no_process_polling_off_darwin(monkeypatch):
    monkeypatch.setattr(
        cursor_service, "config", SimpleNamespace(hide_cursor_enabled=True)
    )
    calls = []
    watcher = CursorHiderWatcher(
        apps_running_provider=lambda: calls.append(1) or True,
        backend=FakeBackend(),
        clock=lambda: 0.0,
        os_name="Linux",
    )
    watcher._poll_once()
    assert calls == []
    assert watcher.cursor_hidden is False


def test_start_does_not_spawn_off_darwin(monkeypatch):
    watcher = CursorHiderWatcher(
        apps_running_provider=lambda: True,
        backend=FakeBackend(),
        os_name="Linux",
    )
    watcher.start()
    assert watcher._thread is None
    assert watcher._is_watching is False
    watcher.stop()  # still safe when never started


def test_start_spawns_on_darwin(monkeypatch):
    watcher, _backend, _state = _make_watcher(monkeypatch)
    watcher.start()
    try:
        assert watcher._is_watching is True
        assert watcher._thread is not None and watcher._thread.is_alive()
    finally:
        watcher.stop()
    assert watcher._is_watching is False


# ── CoreGraphics backend off Darwin ───────────────────────────────────


def test_coregraphics_backend_inert_off_darwin():
    backend = CoreGraphicsCursor(os_name="Linux")
    assert backend.available is False
    assert backend.pointer_location() is None
    assert backend.active_display_ids() == []
    backend.hide_cursor(1)  # must not raise
    backend.show_cursor(1)
