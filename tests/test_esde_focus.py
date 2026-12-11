"""Tests for the "Focus ES-DE" toggle (esde_focus_enabled).

Covers:
  * the AppConfig field default and save/load persistence
  * the flag-file bridge used by the generated ES-DE launch script
  * the watcher's activate-once-per-appearance behavior
  * the generated launch script honoring the setting via the flag file
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import backend.core.config as config_module
from backend.core.config import AppConfig, load_config, save_config
import backend.services.esde_focus_service as focus_service
from backend.services.esde_focus_service import ESDEFocusWatcher, sync_focus_flag


# ── Config ────────────────────────────────────────────────────────────


def test_esde_focus_defaults_to_disabled():
    # Matches comparable opt-in automation settings (e.g. backglass_enabled).
    assert AppConfig().esde_focus_enabled is False


def test_esde_focus_persists_round_trip(tmp_path, monkeypatch):
    cfg_file = tmp_path / "vpx_manager.json"
    monkeypatch.setattr(config_module, "CONFIG_FILE", cfg_file)

    save_config(AppConfig(esde_focus_enabled=True))
    assert load_config().esde_focus_enabled is True

    save_config(AppConfig(esde_focus_enabled=False))
    assert load_config().esde_focus_enabled is False


# ── Flag file bridge ──────────────────────────────────────────────────


def test_sync_focus_flag_creates_and_removes(tmp_path, monkeypatch):
    flag = tmp_path / "support" / "esde_focus_enabled"
    monkeypatch.setattr(focus_service, "focus_flag_path", lambda: flag)

    assert sync_focus_flag(enabled=True) == flag
    assert flag.exists()

    assert sync_focus_flag(enabled=False) == flag
    assert not flag.exists()


# ── Watcher ───────────────────────────────────────────────────────────


def _make_watcher(monkeypatch, enabled=True):
    """Watcher with a scriptable PID provider and a recording activator."""
    monkeypatch.setattr(
        focus_service, "config", SimpleNamespace(esde_focus_enabled=enabled)
    )
    state = {"pid": None}
    calls = []
    watcher = ESDEFocusWatcher(
        pid_provider=lambda: state["pid"],
        activator=lambda pid: calls.append(pid),
        poll_interval=0.01,
    )
    return watcher, state, calls


def test_watcher_activates_once_per_appearance(monkeypatch):
    watcher, state, calls = _make_watcher(monkeypatch)

    watcher._poll_once()  # ES-DE not running
    assert calls == []

    state["pid"] = 123
    watcher._poll_once()  # ES-DE appears
    watcher._poll_once()  # still running — must not re-steal focus
    watcher._poll_once()
    assert calls == [123]

    state["pid"] = None
    watcher._poll_once()  # ES-DE quit
    state["pid"] = 456
    watcher._poll_once()  # ES-DE relaunched (new PID)
    assert calls == [123, 456]


def test_watcher_activates_when_esde_already_running_at_start(monkeypatch):
    watcher, state, calls = _make_watcher(monkeypatch)
    state["pid"] = 123
    watcher._poll_once()
    watcher._poll_once()
    assert calls == [123]


def test_watcher_respects_disabled_setting(monkeypatch):
    watcher, state, calls = _make_watcher(monkeypatch, enabled=False)

    state["pid"] = 123
    watcher._poll_once()
    assert calls == []

    # Enabling the toggle while ES-DE is already running must not
    # retroactively steal focus; only the next appearance counts.
    focus_service.config.esde_focus_enabled = True
    watcher._poll_once()
    assert calls == []

    state["pid"] = None
    watcher._poll_once()
    state["pid"] = 789
    watcher._poll_once()
    assert calls == [789]


# ── Generated launch script ───────────────────────────────────────────


def test_generated_launch_script_checks_focus_flag(tmp_path, monkeypatch):
    import backend.routers.tools as tools

    esde_dir = tmp_path / "esde"
    tables_dir = tmp_path / "tables"
    monkeypatch.setattr(tools, "get_esde_dir", lambda: esde_dir)
    monkeypatch.setattr(tools.config, "tables_dir", str(tables_dir))

    result = asyncio.run(tools.apply_esde_integration())
    assert result.success, result.message

    script = (esde_dir / "scripts" / "launch_vpinball.sh").read_text()
    # The focus restore must be gated on the flag file that mirrors the
    # "Focus ES-DE" setting, so toggling the menu needs no re-integration.
    assert "esde_focus_enabled" in script
    assert '-f "' in script
    if sys.platform != "darwin":
        # The guard must wrap the focus block, not just be mentioned.
        guard_pos = script.index('-f "')
        focus_pos = script.index("Restored ES-DE focus")
        assert guard_pos < focus_pos
