"""Unit tests for backend.services.sparkle_service."""

from pathlib import Path

import pytest

from backend.services import sparkle_service


@pytest.mark.parametrize(
    ("arch", "expected"),
    [
        ("arm64", sparkle_service.SPARKLE_FEED_URL_ARM64),
        ("aarch64", sparkle_service.SPARKLE_FEED_URL_ARM64),
        ("x86_64", sparkle_service.SPARKLE_FEED_URL_X86_64),
        ("ARM64", sparkle_service.SPARKLE_FEED_URL_ARM64),
        ("", None),
        ("ppc", None),
    ],
)
def test_feed_url_for_arch(arch, expected):
    assert sparkle_service.feed_url_for_arch(arch) == expected


def test_init_updater_returns_none_on_linux(monkeypatch):
    monkeypatch.setattr(sparkle_service.sys, "platform", "linux")
    assert sparkle_service.init_updater() is None


def test_init_updater_returns_none_below_macos_12(monkeypatch):
    monkeypatch.setattr(sparkle_service.sys, "platform", "darwin")
    monkeypatch.setattr(sparkle_service, "_macos_major_version", lambda: 11)
    assert sparkle_service.init_updater() is None


def test_init_updater_returns_none_when_framework_missing(monkeypatch):
    monkeypatch.setattr(sparkle_service.sys, "platform", "darwin")
    monkeypatch.setattr(sparkle_service, "_macos_major_version", lambda: 14)
    monkeypatch.setattr(sparkle_service, "framework_path", lambda: None)
    assert sparkle_service.init_updater() is None


def test_init_updater_returns_controller_when_wired(monkeypatch, tmp_path):
    fake_fw = tmp_path / "Sparkle.framework"
    fake_fw.mkdir()
    sentinel = object()
    loaded_paths = []

    def _fake_load(path: Path):
        loaded_paths.append(path)
        return sentinel

    monkeypatch.setattr(sparkle_service.sys, "platform", "darwin")
    monkeypatch.setattr(sparkle_service, "_macos_major_version", lambda: 14)
    monkeypatch.setattr(sparkle_service, "framework_path", lambda: fake_fw)
    monkeypatch.setattr(sparkle_service, "_load_controller", _fake_load)

    controller = sparkle_service.init_updater()
    assert controller is sentinel
    assert loaded_paths == [fake_fw]


def test_init_updater_swallows_loader_exception(monkeypatch, tmp_path):
    fake_fw = tmp_path / "Sparkle.framework"
    fake_fw.mkdir()

    def _boom(_path: Path):
        raise RuntimeError("objc load failed")

    monkeypatch.setattr(sparkle_service.sys, "platform", "darwin")
    monkeypatch.setattr(sparkle_service, "_macos_major_version", lambda: 14)
    monkeypatch.setattr(sparkle_service, "framework_path", lambda: fake_fw)
    monkeypatch.setattr(sparkle_service, "_load_controller", _boom)

    assert sparkle_service.init_updater() is None


def test_build_spec_sets_macos_12_minimum_system_version():
    import re

    spec_path = (
        Path(__file__).resolve().parent.parent
        / "scripts"
        / "build"
        / "VPX_Manager.spec"
    )
    spec_text = spec_path.read_text(encoding="utf-8")
    match = re.search(r"'LSMinimumSystemVersion':\s*'([^']+)'", spec_text)
    assert match is not None
    assert match.group(1) == "12.0"
