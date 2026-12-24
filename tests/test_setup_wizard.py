"""Tests for the setup wizard update: server-side setup state and the
hide-cursor wizard default.

Covers:
  * AppConfig defaults (setup_state "pending", setup_completed_at "",
    hide_cursor_configured False) and save/load persistence
  * No migration: a pre-update config JSON without the new keys loads
    as setup_state "pending" (Aaron's decision: existing users are
    prompted once more after the update)
  * Settings PUT transitions: pending -> dismissed, pending ->
    completed (which stamps setup_completed_at), forward-only
    enforcement (dismissed/completed can never move backwards), and
    invalid values rejected at the model level (FastAPI 422)
  * hide_cursor_configured: only a Settings PUT carrying the
    explicit marker (sent when the user actually toggled the switch)
    marks it configured — a bare hide_cursor_enabled value, which the
    Settings form sends on every save, must not, so an unrelated save
    can never silently defeat the wizard's default-ON
  * GET /api/settings exposes the new fields (the wizard's init reads
    them from there)
  * Frontend source-level checks (the repo has no JS test harness;
    these are the grep-level assertions the design called for):
    localStorage is gone from the wizard, the prompt decision reads
    the server state, dismissal is deliberate-only, the step table is
    keyed by name, and the Check again handlers PUT before they GET
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import backend.core.config as config_module
from backend.core.config import AppConfig, config, load_config, save_config
import backend.routers.settings as settings_router


@pytest.fixture()
def fresh_config(tmp_path, monkeypatch):
    """Point persistence at a temp file and reset the wizard fields."""
    cfg_file = tmp_path / "vpx_manager.json"
    monkeypatch.setattr(config_module, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config, "setup_state", "pending")
    monkeypatch.setattr(config, "setup_completed_at", "")
    monkeypatch.setattr(config, "hide_cursor_enabled", False)
    monkeypatch.setattr(config, "hide_cursor_configured", False)
    return cfg_file


def _put(**fields):
    return asyncio.run(
        settings_router.update_settings(settings_router.SettingsUpdate(**fields))
    )


# ── Config defaults and persistence ─────────────────────────────────


def test_setup_state_defaults():
    cfg = AppConfig()
    assert cfg.setup_state == "pending"
    assert cfg.setup_completed_at == ""
    assert cfg.hide_cursor_configured is False


def test_setup_state_persists_round_trip(fresh_config):
    save_config(
        AppConfig(
            setup_state="completed",
            setup_completed_at="2026-12-17T00:00:00+00:00",
            hide_cursor_configured=True,
        )
    )
    loaded = load_config()
    assert loaded.setup_state == "completed"
    assert loaded.setup_completed_at == "2026-12-17T00:00:00+00:00"
    assert loaded.hide_cursor_configured is True


def test_pre_update_config_loads_as_pending(fresh_config):
    # A config file written before this update has none of the new
    # keys. By Aaron's decision there is no migration/backfill: the
    # install is simply "pending" and gets prompted once more.
    fresh_config.write_text(json.dumps({"tables_dir": "/tmp/tables"}))
    loaded = load_config()
    assert loaded.setup_state == "pending"
    assert loaded.setup_completed_at == ""
    assert loaded.hide_cursor_configured is False


# ── Settings PUT: setup_state transitions ───────────────────────────


def test_put_dismiss_from_pending(fresh_config):
    result = _put(setup_state="dismissed")
    assert result["setup_state"] == "dismissed"
    assert config.setup_state == "dismissed"
    assert config.setup_completed_at == ""
    assert load_config().setup_state == "dismissed"


def test_put_complete_stamps_timestamp(fresh_config):
    result = _put(setup_state="completed")
    assert result["setup_state"] == "completed"
    assert config.setup_state == "completed"
    assert config.setup_completed_at != ""
    loaded = load_config()
    assert loaded.setup_state == "completed"
    assert loaded.setup_completed_at == config.setup_completed_at


def test_put_dismiss_after_complete_does_not_downgrade(fresh_config):
    _put(setup_state="completed")
    stamp = config.setup_completed_at
    result = _put(setup_state="dismissed")
    assert result["setup_state"] == "completed"
    assert config.setup_state == "completed"
    assert config.setup_completed_at == stamp


def test_put_pending_after_dismiss_does_not_reprompt(fresh_config):
    _put(setup_state="dismissed")
    result = _put(setup_state="pending")
    assert result["setup_state"] == "dismissed"
    assert config.setup_state == "dismissed"


def test_put_complete_after_dismiss_moves_forward(fresh_config):
    _put(setup_state="dismissed")
    result = _put(setup_state="completed")
    assert result["setup_state"] == "completed"
    assert config.setup_completed_at != ""


def test_put_without_setup_state_leaves_it_alone(fresh_config):
    _put(setup_state="dismissed")
    _put(tables_dir="/tmp/elsewhere")
    assert config.setup_state == "dismissed"


def test_put_invalid_setup_state_rejected():
    # Literal validation: FastAPI turns this into a 422.
    with pytest.raises(ValidationError):
        settings_router.SettingsUpdate(setup_state="banana")


def test_completed_at_not_client_settable(fresh_config):
    # setup_completed_at is not a SettingsUpdate field, so a client
    # cannot stamp it directly; only the completion transition does.
    assert "setup_completed_at" not in settings_router.SettingsUpdate.model_fields
    _put(setup_state="dismissed")
    assert config.setup_completed_at == ""


# ── Settings PUT: hide_cursor_configured ────────────────────────────


def test_cursor_value_only_put_does_not_mark_configured(fresh_config):
    # The Settings form sends hide_cursor_enabled on EVERY save; a
    # bare value (no marker) saves the value but must not mark the
    # setting configured, or any unrelated save would silently
    # defeat the wizard's default-ON.
    _put(hide_cursor_enabled=True)
    assert config.hide_cursor_enabled is True
    assert config.hide_cursor_configured is False
    assert load_config().hide_cursor_configured is False


def test_cursor_toggle_marker_marks_configured(fresh_config):
    # What the Settings page sends when its switch actually changed,
    # and what the wizard's Displays step sends: value + marker.
    _put(hide_cursor_enabled=True, hide_cursor_configured=True)
    assert config.hide_cursor_enabled is True
    assert config.hide_cursor_configured is True
    assert load_config().hide_cursor_configured is True


def test_cursor_toggle_off_marker_marks_configured(fresh_config):
    # The anti-flip-back guarantee: a user who turned the cursor
    # setting OFF has "configured" it, so the wizard must prefill
    # OFF instead of applying its default-ON.
    _put(hide_cursor_enabled=False, hide_cursor_configured=True)
    assert config.hide_cursor_enabled is False
    assert config.hide_cursor_configured is True


def test_configured_flag_is_forward_only(fresh_config):
    # A payload carrying the flag as False can never un-configure:
    # once the user has chosen, the wizard default stays out of it.
    _put(hide_cursor_configured=True)
    assert config.hide_cursor_configured is True
    _put(hide_cursor_configured=False)
    assert config.hide_cursor_configured is True


def test_unrelated_put_does_not_mark_configured(fresh_config):
    _put(tables_dir="/tmp/elsewhere")
    assert config.hide_cursor_configured is False


def test_configured_flag_accepted_directly(fresh_config):
    result = _put(hide_cursor_configured=True)
    assert result["hide_cursor_configured"] is True
    assert load_config().hide_cursor_configured is True


# ── GET /api/settings exposes the wizard fields ─────────────────────


def test_get_settings_includes_setup_fields(fresh_config):
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    data = asyncio.run(settings_router.get_settings(request))
    assert data["setup_state"] == "pending"
    assert data["setup_completed_at"] == ""
    assert data["hide_cursor_configured"] is False
    assert data["hide_cursor_enabled"] is False


# ── Frontend source-level checks ────────────────────────────────────

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
WIZARD_JS = (FRONTEND / "components" / "setup_wizard.js").read_text()


def _section(source, start_marker, end_marker):
    start = source.index(start_marker)
    end = source.index(end_marker, start + len(start_marker))
    return source[start:end]


def test_no_localstorage_setup_flag_anywhere_in_frontend():
    offenders = []
    for path in FRONTEND.rglob("*.js"):
        if "vpx_setup_completed" in path.read_text():
            offenders.append(str(path))
    assert offenders == []
    assert "localStorage" not in WIZARD_JS


def test_init_prompts_only_when_server_state_pending():
    init_body = _section(WIZARD_JS, "static async init()", "static async show(")
    assert "setup_state" in init_body
    assert "'pending'" in init_body


def test_dismissal_is_deliberate_only():
    # The X and the footer skip write "dismissed"; plain hide()
    # (overlay click, hash change) writes nothing.
    assert "SetupWizard.dismiss()" in WIZARD_JS
    assert "Skip setup for now" in WIZARD_JS
    hide_body = _section(WIZARD_JS, "static hide()", "static async dismiss()")
    assert "setup_state" not in hide_body
    assert "apiFetch" not in hide_body
    dismiss_body = _section(
        WIZARD_JS, "static async dismiss()", "static async finish()"
    )
    assert "'dismissed'" in dismiss_body


def test_finish_writes_completed_and_skip_wizard_label_exists():
    finish_body = _section(WIZARD_JS, "static async finish()", "static next()")
    assert "'completed'" in finish_body
    assert "Skip Wizard" in WIZARD_JS
    # No Resume banner anywhere (Aaron, Addendum 2).
    assert "Resume" not in WIZARD_JS


def test_steps_keyed_by_name_in_order():
    steps_body = _section(WIZARD_JS, "static steps = [", "];")
    names = [
        "welcome",
        "vpx",
        "esde-app",
        "tables-media",
        "displays",
        "nvram",
        "scraper",
        "database",
        "finish",
    ]
    positions = [steps_body.index(f"name: '{name}'") for name in names]
    assert positions == sorted(positions)


def test_saver_switches_on_step_name_not_number():
    saver_body = _section(
        WIZARD_JS, "static async saveCurrentStepData()", "static render()"
    )
    for name in ("vpx", "esde-app", "tables-media", "displays", "scraper"):
        assert f"case '{name}'" in saver_body
    assert "case 2" not in saver_body
    assert "case 3" not in saver_body


def test_check_again_puts_path_before_refetching_status():
    # Each Check again handler must write the path field to settings
    # BEFORE re-entering the tool flow (which re-fetches status), or
    # the backend would probe the old path.
    for handler in ("static async _checkVpxAgain()", "static async _checkEsdeAgain()"):
        body = _section(WIZARD_JS, handler, "static ")
        put_at = body.index("_putSettings")
        get_at = body.index("_enterTool")
        assert put_at < get_at, handler


def test_hide_cursor_wizard_default_logic():
    # Rendered only on darwin, default ON only while unconfigured,
    # and the Displays save writes both keys.
    assert "wiz-hide-cursor" in WIZARD_JS
    assert "hide_cursor_configured" in WIZARD_JS
    saver_body = _section(
        WIZARD_JS, "static async saveCurrentStepData()", "static render()"
    )
    assert "hide_cursor_enabled" in saver_body
    assert "hide_cursor_configured: true" in saver_body
    # Copy matches the Settings page exactly.
    assert "Hide cursor while playing" in WIZARD_JS
    assert (
        "While ES-DE or VPX is running, hide the mouse cursor after it "
        "has been still for 15 seconds. Moving the mouse brings it back."
        in WIZARD_JS
    )


def test_spike_section_copy_names_all_families_at_company_level():
    # Aaron, Dec 21, 2026: the wizard description names the families at
    # company level only, with no detail about which tables are
    # supported and no support levels for unsupported systems.
    assert "VPMU (optional)" in WIZARD_JS
    assert "Stern Spike 1 &amp; Spike 2" in WIZARD_JS
    assert "Spooky Pinball" in WIZARD_JS
    assert "American Pinball" in WIZARD_JS
    assert "Dutch Pinball" in WIZARD_JS
    assert "Spike 3 is not supported yet" not in WIZARD_JS
    assert "wiz-spike-enabled" in WIZARD_JS


def test_spike_section_has_no_folder_picker_or_table_check():
    # The wizard only turns Spike support on and installs VPMU; set
    # building lives in the Spike tool, so the game-code folder field
    # and the per-table check were removed (Aaron, Dec 17, 2026).
    assert "Game Code Folder" not in WIZARD_JS
    assert "wiz-spike-folder" not in WIZARD_JS
    assert "wiz-spike-browse" not in WIZARD_JS
    assert "wiz-spike-check-btn" not in WIZARD_JS
    assert "Check my tables" not in WIZARD_JS
    assert "wiz-spike-tables" not in WIZARD_JS
    assert "_checkSpikeTables" not in WIZARD_JS
    assert "_buildSpikeSet" not in WIZARD_JS
    assert "The folder where you keep your Stern game code downloads" not in WIZARD_JS
    # The VPMU install/update flow and the trimmed copy remain.
    assert "wiz-vpmu-status" in WIZARD_JS
    assert "wiz-vpmu-install" in WIZARD_JS
    assert "Install VPMU for me" in WIZARD_JS
    assert "_startToolInstall('vpmu')" in WIZARD_JS
    assert (
        "Turning this on installs VPMU so VPX is ready for those tables. "
        "You can manage updates and game sets anytime in the VPMU tool "
        "on the Tools page."
        in WIZARD_JS
    )


def test_finish_does_not_claim_success_when_completion_put_fails():
    # Mega-pass Low: finish() used to swallow a failed completion PUT
    # and still show "Setup completed!". It must surface the failure
    # and stay on the step instead.
    finish_body = _section(WIZARD_JS, "static async finish()", "static next()")
    catch_at = finish_body.index("catch")
    error_at = finish_body.index("'error'", catch_at)
    hide_at = finish_body.index("this.hide()")
    # The failure path reports an error and returns before any hide.
    assert error_at < hide_at
    assert "return" in finish_body[catch_at:hide_at]
    assert "Setup completed!" in finish_body


def test_dismiss_timer_cannot_close_a_reopened_wizard():
    # Mega-pass Low: the 1.5 s auto-hide after dismiss() must be a
    # stored, cancellable timer — reopening the wizard within the
    # delay used to get it closed by the stale timer.
    dismiss_body = _section(
        WIZARD_JS, "static async dismiss()", "static async finish()"
    )
    assert "_dismissTimer = setTimeout" in dismiss_body
    show_body = _section(WIZARD_JS, "static async show()", "static hide()")
    assert "clearTimeout(this._dismissTimer)" in show_body
    hide_body = _section(WIZARD_JS, "static hide()", "static async dismiss()")
    assert "clearTimeout(this._dismissTimer)" in hide_body


def test_settings_page_marks_cursor_configured_only_on_change():
    # The Settings page sends the hide_cursor_configured marker only
    # when the switch's value differs from what was rendered.
    settings_js = (FRONTEND / "pages" / "settings.js").read_text()
    assert "_hideCursorInitial" in settings_js
    assert "hide_cursor_configured: true" in settings_js
