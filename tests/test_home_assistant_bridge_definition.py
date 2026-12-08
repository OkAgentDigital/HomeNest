from __future__ import annotations

from uhome_server.config import load_home_assistant_bridge_definition
from uhome_server.services.home_assistant_service import HomeAssistantService


def test_bridge_definition_is_loaded_from_uhome_matter():
    definition = load_home_assistant_bridge_definition()
    assert definition["extension"] == "uHOME-matter"
    assert definition["runtime_owner"] == "uHOME-server"
    assert "uhome.playback.status" in definition["command_allowlist"]
    assert "uhome.launcher.menu" in definition["command_allowlist"]


def test_home_assistant_service_uses_shared_bridge_definition():
    service = HomeAssistantService()
    status = service.status()
    discover = service.discover()
    capabilities = service.execute_command("system.capabilities", {})

    assert status["bridge"] == "uhome-ha"
    assert status["command_allowlist_size"] == len(capabilities["result"]["allowlist"])
    assert discover["entity_count"] == len(discover["entities"])
    assert any(entity["id"] == "uhome.playback" for entity in discover["entities"])
    assert any(entity["id"] == "uhome.launcher" for entity in discover["entities"])


# ── Round 5: transport, one approved light, confirmation policy ─────────────


def test_definition_is_additive_over_the_d2_compatibility_contract():
    """D2 compatibility: the ``uhome.*`` allowlist and entities must not move."""
    definition = load_home_assistant_bridge_definition()
    allowlist = set(definition["command_allowlist"])

    assert {
        "system.capabilities",
        "system.info",
        "uhome.ad_processing.get_mode",
        "uhome.ad_processing.set_mode",
        "uhome.dvr.cancel",
        "uhome.dvr.list_rules",
        "uhome.dvr.schedule",
        "uhome.launcher.menu",
        "uhome.launcher.start",
        "uhome.launcher.status",
        "uhome.launcher.stop",
        "uhome.playback.handoff",
        "uhome.playback.status",
        "uhome.tuner.discover",
        "uhome.tuner.status",
    } <= allowlist

    entity_ids = [entity["id"] for entity in definition["entities"]]
    assert entity_ids == [
        "uhome.system",
        "uhome.tuner",
        "uhome.dvr",
        "uhome.ad_processing",
        "uhome.playback",
        "uhome.launcher",
    ]
    assert definition["version"] == "0.2.0"


def test_definition_declares_the_http_rest_transport():
    transport = load_home_assistant_bridge_definition()["transport"]

    assert transport["kind"] == "http-rest"
    assert transport["base_url_env"] == "HOMENOOK_HA_URL"
    assert transport["token_env"] == "HOMENOOK_HA_TOKEN"
    assert 0 < float(transport["request_timeout_seconds"]) <= 30


def test_definition_declares_exactly_one_light_device():
    devices = load_home_assistant_bridge_definition()["devices"]

    assert len(devices) == 1
    device = devices[0]
    assert device["domain"] == "light"
    assert device["entity_id"].startswith("light.")
    # The operator must name the real entity; nobody may mark it approved for them.
    assert device["approved"] is False


def test_definition_scopes_every_action_to_allowlisted_entities():
    definition = load_home_assistant_bridge_definition()
    allowlist = set(definition["command_allowlist"])
    entity_ids = {device["entity_id"] for device in definition["devices"]}

    actions = definition["actions"]
    assert [action["command"] for action in actions] == [
        "ha.device.turn_on",
        "ha.device.turn_off",
    ]
    for action in actions:
        assert action["command"] in allowlist
        assert action["service"] in {"light.turn_on", "light.turn_off"}
        assert action["entities"]
        assert set(action["entities"]) <= entity_ids
        assert action["confirms"]["state"] in {"on", "off"}


def test_definition_bounds_the_confirmation_policy():
    confirmation = load_home_assistant_bridge_definition()["confirmation"]

    assert isinstance(confirmation["attempts"], int)
    assert 1 <= confirmation["attempts"] <= 5
    backoff = confirmation["backoff_ms"]
    assert backoff and all(isinstance(value, int) and value > 0 for value in backoff)
    assert all(value < 60_000 for value in backoff)
    deadline = float(confirmation["deadline_seconds"])
    assert 0 < deadline <= 30
    assert 0 < float(confirmation["poll_interval_ms"]) < deadline * 1000
    assert confirmation["read_before_retry"] is True


def test_definition_exposes_the_pilot_read_and_action_commands():
    allowlist = set(load_home_assistant_bridge_definition()["command_allowlist"])

    assert {"ha.state.read", "ha.device.turn_on", "ha.device.turn_off"} <= allowlist

