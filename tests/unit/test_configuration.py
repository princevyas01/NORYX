"""Unit tests for configuration and loopback-only network validation."""

from __future__ import annotations

from pathlib import Path

from app.core.configuration import ConfigManager, is_loopback_url


def test_loopback_url_policy() -> None:
    assert is_loopback_url("http://127.0.0.1:8080/upload") is True
    assert is_loopback_url("http://localhost:11434/api") is True
    assert is_loopback_url("https://[::1]:8443/v1") is True

    assert is_loopback_url("https://api.openai.com/v1") is False
    assert is_loopback_url("http://0.0.0.0:8080") is False
    assert is_loopback_url("http://192.168.1.20:8080") is False
    assert is_loopback_url("ftp://127.0.0.1/file") is False
    assert is_loopback_url("not-a-url") is False


def test_config_manager_loads_real_windows_apps() -> None:
    root = Path(__file__).resolve().parents[2]
    cfg = ConfigManager(root)
    assert cfg.defaults["wake"]["phrase"] == "Hey Noryx"
    assert cfg.defaults["voice"]["tts_voice"] == "am_michael"
    assert cfg.local_destinations["policy"]["loopback_only"] is True
    ids = {app.id for app in cfg.applications}
    assert {"chrome", "edge", "vscode", "calculator", "explorer", "settings"}.issubset(ids)
    # Explorer, Calculator, Chrome, Edge, and VS Code are present on this system
    by_id = {app.id: app for app in cfg.applications}
    assert by_id["explorer"].available is True
    assert by_id["calculator"].available is True
    assert by_id["chrome"].available is True
    assert by_id["edge"].available is True
    assert by_id["vscode"].available is True
