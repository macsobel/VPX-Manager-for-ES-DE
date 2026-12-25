"""Tests for the Spike set-database live update check (db_update).

No real network: every check runs against a fake ``opener`` (the
``opener(url, timeout) -> bytes`` seam in db_update._fetch), and the
support directory is a pytest ``tmp_path``.  Fixture databases are
small payloads the real loader (sets_db.parse_database_bytes) accepts
(format_version 3, top-level ``db_version`` date, ``upstream`` repo
stamp, empty data lists).
"""

import hashlib
import http.client
import io
import json
import urllib.request
import urllib.response
from datetime import date, timedelta
from pathlib import Path

import pytest

from backend.services.spike import db_update, sets_db

NOW = 1_700_000_000.0


# ── Fixtures / helpers ──────────────────────────────────────────────


def _bundled_db():
    return sets_db.parse_database_bytes(
        sets_db.bundled_path().read_bytes(), "bundled"
    )


def _bundled_version():
    return db_update._db_version_of(_bundled_db())


def _payload_bytes(db_version, attribution="Test attribution", fh2_roms=None):
    obj = {
        "format_version": 3,
        "db_version": db_version,
        "upstream": {"repo": "VPMUnleashed/vpmu", "commit": None},
        "attribution": attribution,
        "data": {
            "spike2_root": [],
            "spike2_sets": [],
            "spike1_sets": [],
            "cgc_roms": {},
            "fh2_roms": fh2_roms or [],
            "ww_roms": [],
            "totan_files": [],
            "cgc_sets": [],
            "pedretti_sets": [],
            "spooky_sets": [],
            "proc_sets": [],
        },
    }
    return json.dumps(obj).encode("utf-8")


def _manifest_bytes(db_version, raw=None, sha256=None, size=None):
    manifest = {
        "format_version": 3,
        "db_version": db_version,
        "data_file": "sets_db.json",
        "sha256": sha256
        if sha256 is not None
        else hashlib.sha256(raw or b"").hexdigest(),
        "size": size if size is not None else len(raw or b""),
        "counts": {},
    }
    return json.dumps(manifest).encode("utf-8")


class FakeOpener:
    """opener(url, timeout) -> bytes, recording every call."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, timeout=None):
        self.calls.append(url)
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response


def _opener_for(manifest, raw=None):
    responses = {db_update.DB_MANIFEST_URL: manifest}
    if raw is not None:
        responses[db_update.DB_DATA_URL] = raw
    return FakeOpener(responses)


def _plus_days(db_version, days):
    return (date.fromisoformat(db_version) + timedelta(days=days)).isoformat()


def _state(support_dir):
    return json.loads(
        (Path(support_dir) / db_update.STATE_FILENAME).read_text("utf-8")
    )


# ── "current" paths ─────────────────────────────────────────────────


def test_older_manifest_is_current_and_never_fetches_data(tmp_path):
    raw = _payload_bytes("2000-01-01")
    opener = _opener_for(_manifest_bytes("2000-01-01", raw), raw)

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "current"
    assert opener.calls == [db_update.DB_MANIFEST_URL]
    assert not sets_db.downloaded_path(tmp_path).exists()


def test_same_date_same_hash_is_current(tmp_path):
    bundled_raw = sets_db.bundled_path().read_bytes()
    version = _bundled_version()
    manifest = _manifest_bytes(
        version,
        sha256=hashlib.sha256(bundled_raw).hexdigest(),
        size=len(bundled_raw),
    )
    opener = _opener_for(manifest, raw=b"should never be fetched")

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "current"
    assert opener.calls == [db_update.DB_MANIFEST_URL]
    assert not sets_db.downloaded_path(tmp_path).exists()


# ── "updated" paths ─────────────────────────────────────────────────


def test_newer_manifest_updates_and_adopts(tmp_path):
    new_version = _plus_days(_bundled_version(), 1)
    raw = _payload_bytes(new_version)
    opener = _opener_for(_manifest_bytes(new_version, raw), raw)

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "updated"
    downloaded = sets_db.downloaded_path(tmp_path)
    assert downloaded.exists()
    assert downloaded.read_bytes() == raw

    info = db_update.current_db_info(tmp_path)
    assert info["db_version"] == new_version
    assert info["source"] == "downloaded"
    assert sets_db.load_database(tmp_path).source == "downloaded"

    state = _state(tmp_path)
    assert state["last_check"] == NOW
    assert state["adopted_version"] == new_version


def test_same_date_different_hash_adopts_republication(tmp_path):
    version = _bundled_version()
    # Same snapshot date, different bytes (republication). The data
    # itself must differ too: the loader only adopts a downloaded
    # copy whose data differs from the bundled copy's.
    raw = _payload_bytes(
        version,
        attribution="Republished attribution",
        fh2_roms=[["extra.bin", 1, 123]],
    )
    assert hashlib.sha256(raw).hexdigest() != hashlib.sha256(
        sets_db.bundled_path().read_bytes()
    ).hexdigest()
    opener = _opener_for(_manifest_bytes(version, raw), raw)

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "updated"
    assert sets_db.downloaded_path(tmp_path).read_bytes() == raw
    info = db_update.current_db_info(tmp_path)
    assert info["db_version"] == version
    assert info["source"] == "downloaded"
    assert _state(tmp_path)["adopted_version"] == version


# ── "error" paths: nothing is ever adopted ──────────────────────────


def test_hash_mismatch_is_error_and_adopts_nothing(tmp_path):
    new_version = _plus_days(_bundled_version(), 1)
    raw = _payload_bytes(new_version)
    manifest = _manifest_bytes(new_version, raw, sha256="0" * 64)
    opener = _opener_for(manifest, raw)

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "error"
    assert not sets_db.downloaded_path(tmp_path).exists()


def test_data_version_mismatch_is_error(tmp_path):
    manifest_version = _plus_days(_bundled_version(), 2)
    raw = _payload_bytes(_plus_days(_bundled_version(), 1))
    opener = _opener_for(_manifest_bytes(manifest_version, raw), raw)

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "error"
    assert not sets_db.downloaded_path(tmp_path).exists()


def test_oversized_data_is_error(tmp_path):
    new_version = _plus_days(_bundled_version(), 1)
    raw = _payload_bytes(new_version)
    oversized = b"x" * (db_update.MAX_DB_BYTES + 1)
    manifest = _manifest_bytes(
        new_version, raw, size=db_update.MAX_DB_BYTES
    )
    opener = _opener_for(manifest, oversized)

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "error"
    assert not sets_db.downloaded_path(tmp_path).exists()


def test_network_failure_is_error_and_records_attempt(tmp_path):
    opener = FakeOpener({db_update.DB_MANIFEST_URL: OSError("no network")})

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "error"
    assert _state(tmp_path)["last_check"] == NOW


def test_bad_manifest_is_error(tmp_path):
    opener = FakeOpener({db_update.DB_MANIFEST_URL: b"not json"})

    result = db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    assert result == "error"
    assert not sets_db.downloaded_path(tmp_path).exists()


# ── Throttle / disabled ─────────────────────────────────────────────


def test_throttle_blocks_second_call_and_force_bypasses(tmp_path):
    raw = _payload_bytes("2000-01-01")
    opener = _opener_for(_manifest_bytes("2000-01-01", raw), raw)

    assert db_update.check_for_update(tmp_path, now=NOW, opener=opener) == "current"
    calls_after_first = len(opener.calls)

    assert (
        db_update.check_for_update(tmp_path, now=NOW + 60, opener=opener)
        == "throttled"
    )
    assert len(opener.calls) == calls_after_first

    assert (
        db_update.check_for_update(tmp_path, now=NOW + 60, opener=opener, force=True)
        == "current"
    )
    assert len(opener.calls) > calls_after_first


def test_disabled_via_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VPX_MANAGER_DISABLE_SETS_DB_UPDATES", "1")
    opener = FakeOpener({})

    assert db_update.check_for_update(tmp_path, now=NOW, opener=opener) == "disabled"
    assert opener.calls == []


# ── URL validation ──────────────────────────────────────────────────


def test_validate_url_rejects_http_and_other_hosts():
    with pytest.raises(ValueError):
        db_update.validate_url(
            "http://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE"
            "/main/backend/services/spike/sets_db.json"
        )
    with pytest.raises(ValueError):
        db_update.validate_url("https://example.com/sets_db.json")
    with pytest.raises(ValueError):
        db_update._validate_url("https://raw.githubusercontent.com.evil.example/x")
    assert db_update.validate_url(db_update.DB_MANIFEST_URL) == db_update.DB_MANIFEST_URL
    assert db_update.validate_url(db_update.DB_DATA_URL) == db_update.DB_DATA_URL


# ── Status info ─────────────────────────────────────────────────────


def test_current_db_info_shape(tmp_path):
    info = db_update.current_db_info(tmp_path)

    assert info["db_version"] == _bundled_version()
    assert info["source"] == "bundled"
    # The loader's SetsDatabase does not retain the payload's upstream
    # stamp, so these keys exist but may be None.
    assert "upstream_repo" in info
    assert "upstream_commit" in info
    assert info["last_check"] is None
    assert info["last_check_iso"] is None
    assert "sequence" not in info


def test_current_db_info_reports_last_check(tmp_path):
    raw = _payload_bytes("2000-01-01")
    opener = _opener_for(_manifest_bytes("2000-01-01", raw), raw)
    db_update.check_for_update(tmp_path, now=NOW, opener=opener)

    info = db_update.current_db_info(tmp_path)
    assert info["last_check"] == NOW
    assert info["last_check_iso"] is not None
    assert info["last_check_iso"].startswith("2023-11-14")


def _write_downloaded_db(tmp_path, mutate):
    obj = json.loads(sets_db.bundled_path().read_bytes())
    mutate(obj)
    target = sets_db.downloaded_path(tmp_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj), encoding="utf-8")


def test_current_db_info_waiting_sets_from_skipped(tmp_path):
    def mutate(obj):
        obj["quarantine"] = []
        clone = dict(obj["data"]["spooky_sets"][0])
        clone["set"] = "waiting_skip_100"
        clone["input_kind"] = "hologram"
        obj["data"]["spooky_sets"].append(clone)
        obj["data"]["spooky_sets"][0]["title"] += " (fixture)"

    _write_downloaded_db(tmp_path, mutate)
    assert db_update.current_db_info(tmp_path)["waiting_sets"] == [
        {"set": "waiting_skip_100", "sources": ["skipped"]}
    ]


def test_current_db_info_waiting_sets_from_quarantine(tmp_path):
    def mutate(obj):
        obj["quarantine"] = [
            {"set": "waiting_quar_100", "family": "spooky", "reason": "fixture"}
        ]
        obj["data"]["spooky_sets"][0]["title"] += " (fixture)"

    _write_downloaded_db(tmp_path, mutate)
    assert db_update.current_db_info(tmp_path)["waiting_sets"] == [
        {"set": "waiting_quar_100", "sources": ["quarantine"]}
    ]


def test_current_db_info_waiting_sets_union_dedupes(tmp_path):
    def mutate(obj):
        clone = dict(obj["data"]["spooky_sets"][0])
        clone["set"] = "waiting_both_100"
        clone["input_kind"] = "hologram"
        obj["data"]["spooky_sets"].append(clone)
        obj["quarantine"] = [
            {"set": "waiting_both_100", "family": "spooky", "reason": "fixture"}
        ]
        obj["data"]["spooky_sets"][0]["title"] += " (fixture)"

    _write_downloaded_db(tmp_path, mutate)
    assert db_update.current_db_info(tmp_path)["waiting_sets"] == [
        {"set": "waiting_both_100", "sources": ["quarantine", "skipped"]}
    ]


def test_current_db_info_waiting_sets_empty_when_none(tmp_path):
    def mutate(obj):
        obj["quarantine"] = []
        obj["data"]["spooky_sets"][0]["title"] += " (fixture)"

    _write_downloaded_db(tmp_path, mutate)
    assert db_update.current_db_info(tmp_path)["waiting_sets"] == []


# ── Startup thread wrapper ──────────────────────────────────────────


def test_maybe_check_for_update_runs_on_thread(monkeypatch):
    ran = []
    monkeypatch.setattr(
        db_update, "check_for_update", lambda: ran.append(True) or "current"
    )
    thread = db_update.maybe_check_for_update()
    assert thread is not None
    thread.join(timeout=5)
    assert ran == [True]


# ── Tools router endpoints ──────────────────────────────────────────


def test_tools_status_endpoint_returns_current_db_info(monkeypatch):
    import backend.routers.tools as tools

    sentinel = {"db_version": "2026-12-14", "source": "bundled"}
    monkeypatch.setattr(db_update, "current_db_info", lambda *a, **k: sentinel)

    assert tools.get_sets_db_status() is sentinel


def test_tools_check_endpoint_invokes_check_with_force(monkeypatch):
    import backend.routers.tools as tools

    calls = []

    def fake_check(*args, **kwargs):
        calls.append((args, kwargs))
        return "current"

    monkeypatch.setattr(db_update, "check_for_update", fake_check)
    monkeypatch.setattr(
        db_update,
        "current_db_info",
        lambda *a, **k: {"db_version": "2026-12-14", "source": "bundled"},
    )

    result = tools.check_sets_db_now()

    assert calls == [((), {"force": True})]
    assert result["outcome"] == "current"
    assert result["db_version"] == "2026-12-14"
    assert result["source"] == "bundled"


# ── Fetch: redirect validation ──────────────────────────────────────


class _StubTransport(urllib.request.BaseHandler):
    """A fake transport for the sets-db fetch tests.

    Answers from a script of ``{url: (code, location, body)}`` and
    records every URL actually requested, so a test can prove a
    refused redirect was never followed.  Its low handler_order
    puts it ahead of the real HTTP handlers; the production opener
    (with the validating redirect handler) is otherwise untouched.
    """

    handler_order = 100

    def __init__(self, script):
        self.script = script
        self.requested = []

    def http_open(self, req):
        return self._answer(req)

    def https_open(self, req):
        return self._answer(req)

    def _answer(self, req):
        self.requested.append(req.full_url)
        code, location, body = self.script[req.full_url]
        headers = http.client.HTTPMessage()
        if location is not None:
            headers["Location"] = location
        resp = urllib.response.addinfourl(
            io.BytesIO(body), headers, req.full_url, code=code
        )
        resp.msg = "stub"
        return resp


def _fetch_with_transport(monkeypatch, stub):
    real_default_opener = db_update._default_opener

    def opener():
        built = real_default_opener()
        built.add_handler(stub)
        return built

    monkeypatch.setattr(db_update, "_default_opener", opener)


def test_fetch_follows_redirect_on_publishing_host(monkeypatch):
    stub = _StubTransport(
        {
            db_update.DB_MANIFEST_URL: (302, db_update.DB_DATA_URL, b""),
            db_update.DB_DATA_URL: (200, None, b"payload"),
        }
    )
    _fetch_with_transport(monkeypatch, stub)
    assert db_update._fetch(db_update.DB_MANIFEST_URL, 1024) == b"payload"
    assert stub.requested == [
        db_update.DB_MANIFEST_URL,
        db_update.DB_DATA_URL,
    ]


def test_fetch_refuses_redirect_to_foreign_host(monkeypatch):
    stub = _StubTransport(
        {
            db_update.DB_MANIFEST_URL: (
                302,
                "https://example.com/sets_db.json",
                b"",
            ),
        }
    )
    _fetch_with_transport(monkeypatch, stub)
    with pytest.raises(ValueError):
        db_update._fetch(db_update.DB_MANIFEST_URL, 1024)
    # The foreign URL was never requested.
    assert stub.requested == [db_update.DB_MANIFEST_URL]


def test_fetch_direct_response_needs_no_redirect(monkeypatch):
    stub = _StubTransport({db_update.DB_MANIFEST_URL: (200, None, b"direct")})
    _fetch_with_transport(monkeypatch, stub)
    assert db_update._fetch(db_update.DB_MANIFEST_URL, 1024) == b"direct"
    assert stub.requested == [db_update.DB_MANIFEST_URL]


def test_redirect_handler_validates_targets():
    handler = db_update._ValidatingRedirectHandler()
    req = urllib.request.Request(db_update.DB_MANIFEST_URL)
    followed = handler.redirect_request(
        req, None, 302, "Found", {}, db_update.DB_DATA_URL
    )
    assert followed is not None
    assert followed.full_url == db_update.DB_DATA_URL
    with pytest.raises(ValueError):
        handler.redirect_request(
            req,
            None,
            302,
            "Found",
            {},
            "http://raw.githubusercontent.com/downgrade",
        )
