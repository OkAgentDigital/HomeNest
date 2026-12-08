from __future__ import annotations

import json

from uhome_server.config import (
    HA_TOKEN_ENV,
    HA_URL_ENV,
    JSONConfigStore,
    bootstrap_runtime,
    get_homenook_state_dir,
    get_runtime_settings,
    get_udos_home,
    resolve_ha_bridge_enabled,
)
from uhome_server.services.home_assistant_service import HomeAssistantService


def test_runtime_settings_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("JELLYFIN_URL", "http://jellyfin.local:8096")
    monkeypatch.setenv("HA_BRIDGE_ENABLED", "true")
    settings = get_runtime_settings(tmp_path)
    assert settings.config_path == tmp_path / "memory" / "config" / "uhome.json"
    assert settings.legacy_config_path == tmp_path / "memory" / "config" / "wizard.json"
    assert settings.ha_bridge_enabled is True
    assert settings.jellyfin_url == "http://jellyfin.local:8096"


def test_bootstrap_runtime_creates_expected_paths(tmp_path):
    report = bootstrap_runtime(tmp_path)
    assert report["ok"] is True
    assert (tmp_path / "memory" / "config").exists()
    assert (tmp_path / "memory" / "workspace" / "settings").exists()
    assert (tmp_path / "memory" / "bank" / "uhome").exists()
    assert report["legacy_config_fallback"] is False


def test_json_config_store_uses_wizard_fallback(tmp_path):
    legacy_path = tmp_path / "memory" / "config" / "wizard.json"
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(json.dumps({"ha_bridge_enabled": True}), encoding="utf-8")
    store = JSONConfigStore(path=tmp_path / "memory" / "config" / "uhome.json")
    assert store.get("ha_bridge_enabled", False) is True


def test_json_config_store_prefers_legacy_uhome_over_wizard(tmp_path):
    base = tmp_path / "memory" / "config"
    base.mkdir(parents=True, exist_ok=True)
    (base / "legacy-uhome.json").write_text(
        json.dumps({"ha_bridge_enabled": True}), encoding="utf-8"
    )
    (base / "wizard.json").write_text(json.dumps({"ha_bridge_enabled": False}), encoding="utf-8")
    store = JSONConfigStore(path=base / "uhome.json")
    assert store.get("ha_bridge_enabled", False) is True


def test_json_config_store_writes_canonical_path(tmp_path):
    config_path = tmp_path / "memory" / "config" / "uhome.json"
    store = JSONConfigStore(path=config_path)
    store.set("JELLYFIN_URL", "http://localhost:8096")
    payload = json.loads(config_path.read_text(encoding="utf-8"))
    assert payload["JELLYFIN_URL"] == "http://localhost:8096"


# ── UDOS_HOME resolution (P2-3) ─────────────────────────────────────────────


def test_udos_home_prefers_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("UDOS_HOME", str(tmp_path / "from_env"))
    monkeypatch.setattr("uhome_server.config.get_repo_root", lambda: tmp_path / "repo")
    config_dir = tmp_path / "repo" / "memory" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "uhome.json").write_text(
        json.dumps({"UDOS_HOME": str(tmp_path / "from_settings")}), encoding="utf-8"
    )

    assert get_udos_home() == tmp_path / "from_env"


def test_udos_home_falls_back_to_the_repository_settings(monkeypatch, tmp_path):
    monkeypatch.delenv("UDOS_HOME", raising=False)
    monkeypatch.setattr("uhome_server.config.get_repo_root", lambda: tmp_path / "repo")
    config_dir = tmp_path / "repo" / "memory" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "uhome.json").write_text(
        json.dumps({"UDOS_HOME": str(tmp_path / "from_settings")}), encoding="utf-8"
    )

    assert get_udos_home() == tmp_path / "from_settings"
    assert get_homenook_state_dir() == tmp_path / "from_settings" / "homenook"


def test_udos_home_honours_a_legacy_settings_file(monkeypatch, tmp_path):
    monkeypatch.delenv("UDOS_HOME", raising=False)
    monkeypatch.setattr("uhome_server.config.get_repo_root", lambda: tmp_path / "repo")
    config_dir = tmp_path / "repo" / "memory" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "wizard.json").write_text(
        json.dumps({"UDOS_HOME": str(tmp_path / "legacy_home")}), encoding="utf-8"
    )

    assert get_udos_home() == tmp_path / "legacy_home"


def test_udos_home_defaults_to_the_ecosystem_location(monkeypatch, tmp_path):
    monkeypatch.delenv("UDOS_HOME", raising=False)
    monkeypatch.setattr("uhome_server.config.get_repo_root", lambda: tmp_path / "repo")
    monkeypatch.setattr("uhome_server.config.Path.home", lambda: tmp_path / "home")

    assert get_udos_home() == tmp_path / "home" / "Code" / ".udos"


# ── Home Assistant bridge enablement (round 5) ──────────────────────────────


def _clear_ha_env(monkeypatch) -> None:
    for name in ("HOMENOOK_ENABLE_HA", "HA_BRIDGE_ENABLED", "ha_bridge_enabled"):
        monkeypatch.delenv(name, raising=False)


def test_homenook_enable_ha_alone_enables_settings_and_service(monkeypatch, tmp_path):
    """`app.py` mounts the routes on this variable, so the service must agree."""
    _clear_ha_env(monkeypatch)
    monkeypatch.setenv("HOMENOOK_ENABLE_HA", "1")

    settings = get_runtime_settings(tmp_path)
    assert settings.ha_bridge_enabled is True
    assert settings.to_dict()["ha_bridge_enabled"] is True
    assert resolve_ha_bridge_enabled(tmp_path) is True
    assert HomeAssistantService().is_enabled() is True


def test_ha_bridge_enabled_alone_still_enables_settings_and_service(monkeypatch, tmp_path):
    _clear_ha_env(monkeypatch)
    monkeypatch.setenv("HA_BRIDGE_ENABLED", "true")

    settings = get_runtime_settings(tmp_path)
    assert settings.ha_bridge_enabled is True
    assert resolve_ha_bridge_enabled(tmp_path) is True
    assert HomeAssistantService().is_enabled() is True


def test_bridge_is_disabled_when_neither_variable_is_set(monkeypatch, tmp_path):
    _clear_ha_env(monkeypatch)

    settings = get_runtime_settings(tmp_path)
    assert settings.ha_bridge_enabled is False
    assert resolve_ha_bridge_enabled(tmp_path) is False
    assert HomeAssistantService().is_enabled() is False


def test_stored_settings_key_still_enables_the_bridge(monkeypatch, tmp_path):
    _clear_ha_env(monkeypatch)
    config_dir = tmp_path / "memory" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "uhome.json").write_text(json.dumps({"ha_bridge_enabled": True}), encoding="utf-8")

    assert resolve_ha_bridge_enabled(tmp_path) is True


def test_runtime_settings_report_token_presence_without_the_value(monkeypatch, tmp_path):
    _clear_ha_env(monkeypatch)
    monkeypatch.setenv(HA_URL_ENV, "http://127.0.0.1:8123")
    monkeypatch.setenv(HA_TOKEN_ENV, "super-secret-token")

    payload = get_runtime_settings(tmp_path).to_dict()
    assert payload["ha_url"] == "http://127.0.0.1:8123"
    assert payload["ha_url_configured"] is True
    assert payload["ha_token_configured"] is True
    assert "super-secret-token" not in json.dumps(payload)
    assert not any("super-secret-token" in str(value) for value in payload.values())

