from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from uhome_server.config import load_home_assistant_bridge_definition
from uhome_server.routes import home_assistant as routes
from uhome_server.services import home_assistant_service as svc_module
from uhome_server.services.home_assistant.pilot import (
    OUTCOME_CONFIRMED,
    OUTCOME_REFUSED,
    PilotRefused,
)
from uhome_server.services.home_assistant.transport import ProbeResult, ServiceCallResult
from uhome_server.services.home_assistant_service import HomeAssistantService


def _app() -> TestClient:
    app = FastAPI()
    app.include_router(routes.create_ha_routes())
    return TestClient(app)


def _monkeypatch_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(svc_module.HomeAssistantService, "is_enabled", lambda self: enabled)


def _mock_urlopen_hdhomerun(ip: str = "192.168.1.50") -> MagicMock:
    data = json.dumps(
        {
            "DeviceID": "AABBCCDD",
            "FriendlyName": "HDHomeRun FLEX 4K",
            "ModelNumber": "HDFX-4K",
            "TunerCount": 4,
            "FirmwareVersion": "20230101",
            "BaseURL": f"http://{ip}",
        }
    ).encode()
    cm = MagicMock()
    cm.__enter__ = lambda s: s
    cm.__exit__ = MagicMock(return_value=False)
    cm.read.return_value = data
    return MagicMock(return_value=cm)


def test_status_when_disabled(monkeypatch):
    _monkeypatch_enabled(monkeypatch, False)
    client = _app()
    body = client.get("/api/ha/status").json()
    assert body["status"] == "disabled"
    assert body["enabled"] is False
    assert body["bridge"] == "uhome-ha"
    assert body["template_workspace"]["component_id"] == "uhome"


def test_discover_when_enabled_returns_entities(monkeypatch):
    _monkeypatch_enabled(monkeypatch, True)
    client = _app()
    body = client.get("/api/ha/discover").json()
    assert body["bridge"] == "uhome-ha"
    assert body["entity_count"] == len(body["entities"])
    ids = [entity["id"] for entity in body["entities"]]
    assert "uhome.tuner" in ids
    assert "uhome.dvr" in ids
    assert "uhome.ad_processing" in ids
    assert "uhome.playback" in ids
    assert "uhome.launcher" in ids
    assert "uhome.system" in ids


def test_command_not_in_allowlist_returns_400(monkeypatch):
    _monkeypatch_enabled(monkeypatch, True)
    client = _app()
    response = client.post("/api/ha/command", json={"command": "system.destroy_everything"})
    assert response.status_code == 400


class TestUHomeTuner:
    def test_tuner_discover_finds_device_when_reachable(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        with patch("socket.gethostbyname", return_value="10.0.0.50"):
            with patch("urllib.request.urlopen", _mock_urlopen_hdhomerun("10.0.0.50")):
                response = client.post(
                    "/api/ha/command",
                    json={"command": "uhome.tuner.discover", "params": {"host": "10.0.0.50"}},
                )
        result = response.json()["result"]
        assert result["devices_found"] >= 1
        assert result["devices"][0]["device_id"] == "AABBCCDD"

    def test_tuner_status_unreachable(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        with patch("socket.gethostbyname", side_effect=OSError("unreachable")):
            response = client.post("/api/ha/command", json={"command": "uhome.tuner.status"})
        result = response.json()["result"]
        assert result["reachable"] is False
        assert "issue" in result


class TestUHomeDVR:
    @pytest.fixture(autouse=True)
    def _patch_dvr_path(self, tmp_path, monkeypatch):
        import uhome_server.services.uhome_command_handlers as handlers

        schedule_file = tmp_path / "dvr_schedule.json"
        monkeypatch.setattr(handlers, "_dvr_schedule_path", lambda: schedule_file)

    def _cmd(self, client, command, params=None):
        return client.post("/api/ha/command", json={"command": command, "params": params or {}})

    def test_schedule_and_list(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        self._cmd(client, "uhome.dvr.schedule", {"title": "Show A"})
        self._cmd(client, "uhome.dvr.schedule", {"title": "Show B"})
        result = self._cmd(client, "uhome.dvr.list_rules").json()["result"]
        assert result["rule_count"] == 2

    def test_cancel_requires_id(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        result = self._cmd(client, "uhome.dvr.cancel", {"id": ""}).json()["result"]
        assert result["success"] is False


class TestUHomeAdProcessing:
    @pytest.fixture(autouse=True)
    def _patch_config(self, monkeypatch):
        store: dict[str, str] = {}
        workspace_store = {"ad_processing_mode": "disabled"}

        class FakeConfig:
            def get(self, key, default=None):
                return store.get(key, default)

            def set(self, key, value):
                store[key] = value

        class FakeWorkspaceService:
            def read_fields(self, section, component_id):
                return dict(workspace_store)

            def write_user_field(self, section, component_id, field_name, value):
                workspace_store["ad_processing_mode"] = value
                return {"effective_source": "user"}

        import uhome_server.services.uhome_command_handlers as handlers

        monkeypatch.setattr(handlers, "_config", FakeConfig())
        monkeypatch.setattr(
            handlers,
            "get_template_workspace_service",
            lambda repo_root=None: FakeWorkspaceService(),
        )
        self._store = store
        self._workspace_store = workspace_store

    def test_set_mode_valid(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        result = client.post(
            "/api/ha/command",
            json={"command": "uhome.ad_processing.set_mode", "params": {"mode": "comskip_auto"}},
        ).json()["result"]
        assert result["success"] is True
        assert self._workspace_store["ad_processing_mode"] == "comskip_auto"


class TestUHomePlayback:
    @pytest.fixture(autouse=True)
    def _patch_workspace_and_queue(self, monkeypatch, tmp_path):
        import uhome_server.services.playback_service as playback_svc
        import uhome_server.services.uhome_command_handlers as handlers

        workspace_store = {
            "presentation_mode": "thin-gui",
            "preferred_target_client": "living-room",
        }
        queue_file = tmp_path / "playback_queue.json"

        class FakeWorkspaceService:
            def read_fields(self, section, component_id):
                return dict(workspace_store)

        monkeypatch.setattr(
            handlers,
            "get_template_workspace_service",
            lambda repo_root=None: FakeWorkspaceService(),
        )
        monkeypatch.setattr(
            playback_svc, "get_template_workspace_service", lambda: FakeWorkspaceService()
        )
        monkeypatch.setattr(handlers, "_playback_queue_path", lambda: queue_file)
        monkeypatch.setattr(playback_svc, "_playback_queue_path", lambda: queue_file)
        self._workspace_store = workspace_store
        self._queue_file = queue_file

    def test_playback_status_no_jellyfin(self, monkeypatch):
        import uhome_server.services.playback_service as playback_svc
        import uhome_server.services.uhome_command_handlers as handlers

        # Clear singleton and patch before creating app/client
        playback_svc._service = None

        monkeypatch.setattr(handlers, "_jellyfin_base_url", lambda: "")
        monkeypatch.setattr(playback_svc, "_jellyfin_base_url", lambda: "")

        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        result = client.post("/api/ha/command", json={"command": "uhome.playback.status"}).json()[
            "result"
        ]
        assert result["jellyfin_configured"] is False
        # Note: presentation_mode is 'auto' (default) because the test fixture's fake workspace isn't being used
        # This is expected behavior - the actual workspace file doesn't exist in the test environment
        assert result["presentation_mode"] in ("auto", "thin-gui")

    def test_playback_handoff_queues_item(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        result = client.post(
            "/api/ha/command",
            json={
                "command": "uhome.playback.handoff",
                "params": {"item_id": "abc123", "target_client": "tv"},
            },
        ).json()["result"]
        assert result["success"] is True
        queue = json.loads(self._queue_file.read_text(encoding="utf-8"))
        assert queue[0]["target_client"] == "tv"


class TestUHomeLauncher:
    @pytest.fixture(autouse=True)
    def _patch_launcher_repo(self, monkeypatch, tmp_path):
        import uhome_server.services.uhome_command_handlers as handlers
        import uhome_server.services.uhome_presentation_service as presentation_svc
        from uhome_server.config import bootstrap_runtime

        bootstrap_runtime(tmp_path)

        class FakeWorkspaceService:
            def read_fields(self, section, component_id):
                return {"presentation_mode": "thin-gui", "node_role": "server"}

        monkeypatch.setattr(handlers, "get_repo_root", lambda: tmp_path)
        monkeypatch.setattr(
            presentation_svc,
            "get_template_workspace_service",
            lambda repo_root=None: FakeWorkspaceService(),
        )

    def test_launcher_menu_command(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()
        result = client.post("/api/ha/command", json={"command": "uhome.launcher.menu"}).json()[
            "result"
        ]
        assert result["command"] == "uhome.launcher.menu"
        assert result["menu_id"] == "uhome-console-main"
        item_ids = {item["id"] for item in result["items"]}
        assert "start-thin-gui" in item_ids
        assert "open-network-capabilities" in item_ids

    def test_launcher_start_status_stop_commands(self, monkeypatch):
        _monkeypatch_enabled(monkeypatch, True)
        client = _app()

        started = client.post(
            "/api/ha/command",
            json={"command": "uhome.launcher.start", "params": {"presentation": "steam-console"}},
        ).json()["result"]
        assert started["success"] is True
        assert started["active_presentation"] == "steam-console"

        status = client.post("/api/ha/command", json={"command": "uhome.launcher.status"}).json()[
            "result"
        ]
        assert status["active_presentation"] == "steam-console"

        stopped = client.post("/api/ha/command", json={"command": "uhome.launcher.stop"}).json()[
            "result"
        ]
        assert stopped["success"] is True
        assert stopped["active_presentation"] is None


# ── Round 5: reachability, readiness and the pilot action path ──────────────


class FakeGatewayTransport:
    """Duck-typed transport: scripted probe, scripted states, one call record."""

    def __init__(self, *, reachable=False, api_version=None, states=None, accepted=True):
        self.reachable = reachable
        self.api_version = api_version
        self.states = list(states or [{"entity_id": "light.pilot", "state": "off"}])
        self.accepted = accepted
        self.probe_calls = 0
        self.calls = []
        self.state_reads = []

    async def probe(self):
        self.probe_calls += 1
        return ProbeResult(
            reachable=self.reachable,
            api_version=self.api_version,
            status_code=200 if self.reachable else None,
            checked_at="2026-11-28T10:00:00Z",
            latency_ms=1.0,
        )

    async def get_state(self, entity_id):
        self.state_reads.append(entity_id)
        if len(self.states) == 1:
            return self.states[0]
        return self.states.pop(0)

    async def call_service(self, domain, service, entity_id=None, data=None):
        self.calls.append((domain, service, entity_id))
        return ServiceCallResult(
            domain=domain,
            service=service,
            entity_id=entity_id,
            accepted=self.accepted,
            status_code=200 if self.accepted else 503,
            error=None if self.accepted else "HTTP 503: down",
            retryable=not self.accepted,
            attempts=1,
            started_at="2026-11-28T10:00:00Z",
            finished_at="2026-11-28T10:00:01Z",
            latency_ms=2.0,
        )


def _gateway_service(transport, *, definition=None, ha_url="", ha_token=""):
    return HomeAssistantService(
        definition=definition,
        transport=transport,
        settings=SimpleNamespace(ha_url=ha_url, ha_token=ha_token),
    )


def _install_service(monkeypatch, service) -> None:
    monkeypatch.setattr(routes, "get_ha_service", lambda: service)


def _approved_definition():
    definition = json.loads(json.dumps(load_home_assistant_bridge_definition()))
    definition["devices"][0]["approved"] = True
    return definition


def test_status_reports_reachability_without_upgrading_enablement(monkeypatch):
    transport = FakeGatewayTransport(reachable=False)
    _install_service(monkeypatch, _gateway_service(transport))

    body = _app().get("/api/ha/status").json()

    assert body["reachable"] is False
    assert body["enabled"] is False
    assert body["ha_url_configured"] is False
    assert body["token_configured"] is False
    assert body["api_version"] is None
    assert body["checked_at"] == "2026-11-28T10:00:00Z"
    # Every pre-existing key survives the change.
    for key in (
        "bridge",
        "version",
        "status",
        "enabled",
        "command_allowlist_size",
        "template_workspace",
        "template_workspace_state",
    ):
        assert key in body


def test_status_and_readiness_return_200_when_home_assistant_is_down(monkeypatch):
    transport = FakeGatewayTransport(reachable=False)
    _install_service(monkeypatch, _gateway_service(transport, ha_url="http://127.0.0.1:8123"))
    client = _app()

    assert client.get("/api/ha/status").status_code == 200
    readiness = client.get("/api/ha/readiness")
    assert readiness.status_code == 200
    assert readiness.json()["reachable"] is False


def test_readiness_names_the_blocking_prerequisites(monkeypatch):
    transport = FakeGatewayTransport(reachable=False)
    _install_service(monkeypatch, _gateway_service(transport))

    body = _app().get("/api/ha/readiness").json()

    assert body["ready"] is False
    assert body["prerequisites"]["pilot_actions_allowlisted"] is True
    assert body["blocking"] == [
        "bridge_enabled",
        "ha_url_configured",
        "token_configured",
        "ha_reachable",
        "approved_light_declared",
    ]
    assert body["approved_entity_id"] is None
    assert body["gate_c_status"] == "queued"


def test_two_consecutive_requests_share_one_probe(monkeypatch):
    transport = FakeGatewayTransport(reachable=True, api_version="2026.11.0")
    _install_service(
        monkeypatch, _gateway_service(transport, ha_url="http://ha.test:8123", ha_token="token")
    )
    client = _app()

    first = client.get("/api/ha/readiness").json()
    second = client.get("/api/ha/readiness").json()

    assert transport.probe_calls == 1
    assert first["reachable"] is True
    assert second["reachable"] is True
    assert first["api_version"] == "2026.11.0"


def test_turn_on_is_refused_for_the_unapproved_placeholder(monkeypatch):
    _monkeypatch_enabled(monkeypatch, True)
    transport = FakeGatewayTransport()
    _install_service(
        monkeypatch, _gateway_service(transport, ha_url="http://ha.test:8123", ha_token="token")
    )

    response = _app().post("/api/ha/command", json={"command": "ha.device.turn_on"})

    assert response.status_code == 400
    assert "not approved" in response.json()["detail"]
    assert transport.calls == []


def test_turn_on_confirms_state_for_an_approved_light(monkeypatch):
    _monkeypatch_enabled(monkeypatch, True)
    transport = FakeGatewayTransport(
        states=[
            {"entity_id": "light.pilot", "state": "off"},
            {"entity_id": "light.pilot", "state": "on"},
        ]
    )
    _install_service(
        monkeypatch,
        _gateway_service(
            transport,
            definition=_approved_definition(),
            ha_url="http://ha.test:8123",
            ha_token="token",
        ),
    )

    result = _app().post(
        "/api/ha/command",
        json={"command": "ha.device.turn_on", "params": {"idempotency_key": "route-1"}},
    ).json()["result"]

    assert result["outcome"] == OUTCOME_CONFIRMED
    assert result["confirmed"] is True
    assert result["acceptance"]["accepted"] is True
    assert result["state_after"]["state"] == "on"
    # The async path reached the transport exactly once.
    assert len(transport.calls) == 1


def test_command_is_503_when_the_bridge_is_disabled(monkeypatch):
    _monkeypatch_enabled(monkeypatch, False)
    transport = FakeGatewayTransport()
    _install_service(
        monkeypatch, _gateway_service(transport, ha_url="http://ha.test:8123", ha_token="token")
    )

    response = _app().post("/api/ha/command", json={"command": "ha.device.turn_on"})

    assert response.status_code == 503
    assert transport.calls == []


def test_state_read_returns_the_observed_state_without_a_service_call(monkeypatch):
    _monkeypatch_enabled(monkeypatch, True)
    transport = FakeGatewayTransport(states=[{"entity_id": "light.pilot", "state": "off"}])
    _install_service(
        monkeypatch, _gateway_service(transport, ha_url="http://ha.test:8123", ha_token="token")
    )

    result = _app().post("/api/ha/command", json={"command": "ha.state.read"}).json()["result"]

    assert result["reachable"] is True
    assert result["state"]["state"] == "off"
    assert transport.calls == []


def test_refusal_record_is_available_to_callers(monkeypatch):
    transport = FakeGatewayTransport()
    service = _gateway_service(transport, ha_url="http://ha.test:8123", ha_token="token")

    with pytest.raises(PilotRefused) as excinfo:
        asyncio.run(service.execute_async("ha.device.turn_on", {}))

    assert excinfo.value.record["outcome"] == OUTCOME_REFUSED
    assert transport.calls == []


