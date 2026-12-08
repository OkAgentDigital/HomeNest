from __future__ import annotations

import json
from pathlib import Path

from uhome_server.config import (
    JSONConfigStore,
    bootstrap_runtime,
    get_homenook_state_dir,
    get_runtime_settings,
    get_udos_home,
)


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

