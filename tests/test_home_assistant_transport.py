"""Fixture-transport tests for the Home Assistant REST transport.

No network is touched: every case drives ``httpx.MockTransport``. The repo has no
async test plugin, so each case runs the coroutine with ``asyncio.run``.
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx

from uhome_server.config import load_home_assistant_bridge_definition
from uhome_server.services.home_assistant.transport import (
    HomeAssistantTransport,
    RetryPolicy,
    transport_from_definition,
)

BASE_URL = "http://ha.test:8123"
TOKEN = "s3cret-token"


class RecordingTransport:
    """``httpx.MockTransport`` handler that records the request order."""

    def __init__(self, responder):
        self._responder = responder
        self.requests: list[tuple[str, str]] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        self.headers.append(dict(request.headers))
        return self._responder(request)

    @property
    def service_calls(self) -> list[tuple[str, str]]:
        return [item for item in self.requests if item[1].startswith("/api/services/")]

    @property
    def state_reads(self) -> list[tuple[str, str]]:
        return [item for item in self.requests if item[1].startswith("/api/states/")]


class FakeClock:
    """Monotonic clock used as a test double for retry and deadline bounds."""

    def __init__(self, start: float = 1000.0, step: float = 0.01) -> None:
        self.now = start
        self._step = step

    def __call__(self) -> float:
        self.now += self._step
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _transport(handler, *, clock=None, sleeps=None, policy=None) -> HomeAssistantTransport:
    resolved_clock = clock or FakeClock()
    delays = sleeps if sleeps is not None else []

    async def _sleep(seconds):
        delays.append(seconds)
        if isinstance(resolved_clock, FakeClock):
            resolved_clock.advance(seconds)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return HomeAssistantTransport(
        BASE_URL,
        TOKEN,
        client=client,
        retry_policy=policy,
        clock=resolved_clock,
        sleep=_sleep,
    )


def test_accepted_service_call_is_recorded_as_acceptance_only():
    handler = RecordingTransport(
        lambda request: httpx.Response(200, json=[{"entity_id": "light.pilot"}])
    )
    transport = _transport(handler)

    result = asyncio.run(transport.call_service("light", "turn_on", "light.pilot"))

    assert result.accepted is True
    assert result.status_code == 200
    assert result.attempts == 1
    assert result.state_reads == 0
    assert transport.service_calls == 1
    # A 200 is acceptance, not confirmation: nothing was read back here.
    assert len(handler.state_reads) == 0
    assert handler.requests == [("POST", "/api/services/light/turn_on")]


def test_rejected_credential_is_never_retried():
    handler = RecordingTransport(
        lambda request: httpx.Response(401, json={"message": "unauthorized"})
    )
    sleeps: list[float] = []
    transport = _transport(handler, sleeps=sleeps)

    result = asyncio.run(transport.call_service("light", "turn_on", "light.pilot"))

    assert result.accepted is False
    assert result.retryable is False
    assert result.status_code == 401
    assert result.attempts == 1
    assert transport.service_calls == 1
    assert sleeps == []
    assert len(handler.state_reads) == 0


def test_connect_timeout_is_bounded_and_reads_state_before_each_retry():
    def responder(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect timed out")

    handler = RecordingTransport(responder)
    sleeps: list[float] = []
    transport = _transport(handler, sleeps=sleeps)

    result = asyncio.run(transport.call_service("light", "turn_on", "light.pilot"))

    assert result.accepted is False
    assert result.retryable is True
    assert result.attempts == transport.retry_policy.attempts
    assert transport.service_calls <= transport.retry_policy.attempts
    assert "timeout" in (result.error or "").lower()

    paths = [path for _method, path in handler.requests]
    # Every retry is preceded by a state read (Gate C: observe before re-issuing).
    assert paths == [
        "/api/services/light/turn_on",
        "/api/states/light.pilot",
        "/api/services/light/turn_on",
        "/api/states/light.pilot",
        "/api/services/light/turn_on",
    ]
    assert result.state_reads == 2
    assert sleeps == [0.5, 1.0]


def test_retryable_server_error_stops_at_the_attempt_bound():
    handler = RecordingTransport(lambda request: httpx.Response(503, json={"message": "down"}))
    transport = _transport(handler)

    result = asyncio.run(transport.call_service("light", "turn_on", "light.pilot"))

    assert result.accepted is False
    assert result.retryable is True
    assert result.attempts == 3
    assert transport.service_calls == 3


def test_confirmation_deadline_stops_the_retry_loop():
    class FrozenClock(FakeClock):
        def __call__(self) -> float:
            return self.now

    clock = FrozenClock()
    handler = RecordingTransport(lambda request: httpx.Response(503, json={"message": "down"}))

    async def _sleep(seconds):
        clock.advance(seconds)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = HomeAssistantTransport(
        BASE_URL,
        TOKEN,
        client=client,
        retry_policy=RetryPolicy(attempts=5, backoff_ms=(4000, 4000), deadline_seconds=5.0),
        clock=clock,
        sleep=_sleep,
    )

    result = asyncio.run(transport.call_service("light", "turn_on", "light.pilot"))

    assert result.accepted is False
    # The 5 s deadline is reached before the 5-attempt bound.
    assert result.attempts == 2
    assert transport.service_calls == 2


def test_token_never_appears_in_the_result_or_the_log(caplog):
    caplog.set_level(logging.INFO, logger="ha-transport")

    def responder(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {BASE_URL} using {TOKEN}")

    handler = RecordingTransport(responder)
    transport = _transport(handler)

    result = asyncio.run(transport.call_service("light", "turn_on", "light.pilot"))

    payload = json.dumps(result.to_dict())
    assert TOKEN not in payload
    assert "***" in (result.error or "")
    assert TOKEN not in caplog.text
    # The token still reaches the instance, in the header only.
    assert handler.headers[0]["authorization"] == f"Bearer {TOKEN}"


def test_get_state_returns_none_instead_of_raising():
    handler = RecordingTransport(lambda request: httpx.Response(404, json={}))
    transport = _transport(handler)
    assert asyncio.run(transport.get_state("light.pilot")) is None

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    transport = _transport(RecordingTransport(boom))
    assert asyncio.run(transport.get_state("light.pilot")) is None


def test_probe_reports_reachability_and_version():
    handler = RecordingTransport(
        lambda request: httpx.Response(200, json={"version": "2026.11.0", "location_name": "Home"})
    )
    transport = _transport(handler)

    probe = asyncio.run(transport.probe())

    assert probe.reachable is True
    assert probe.api_version == "2026.11.0"
    assert probe.status_code == 200
    assert probe.checked_at.endswith("Z")
    assert handler.requests == [("GET", "/api/config")]


def test_probe_is_bounded_and_never_raises():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    transport = _transport(RecordingTransport(boom))

    probe = asyncio.run(transport.probe())

    assert probe.reachable is False
    assert probe.error
    assert probe.api_version is None


def test_probe_marks_an_unauthorized_instance_reachable():
    handler = RecordingTransport(lambda request: httpx.Response(401, json={"message": "nope"}))
    transport = _transport(handler)

    probe = asyncio.run(transport.probe())

    # The instance answered, so it exists; the credential is wrong.
    assert probe.reachable is True
    assert probe.error == "unauthorized"
    assert probe.api_version is None


def test_transport_without_a_base_url_performs_no_request():
    handler = RecordingTransport(lambda request: httpx.Response(200, json={}))
    assert transport_from_definition("", TOKEN, load_home_assistant_bridge_definition()) is None

    bare = HomeAssistantTransport("", TOKEN)
    result = asyncio.run(bare.call_service("light", "turn_on", "light.pilot"))
    assert result.accepted is False
    assert result.attempts == 0
    assert bare.service_calls == 0
    assert handler.requests == []


def test_retry_policy_mirrors_the_bridge_definition():
    definition = load_home_assistant_bridge_definition()
    policy = RetryPolicy.from_definition(definition)

    assert policy.attempts == definition["confirmation"]["attempts"]
    assert list(policy.backoff_ms) == definition["confirmation"]["backoff_ms"]
    assert policy.deadline_seconds == definition["confirmation"]["deadline_seconds"]
    assert policy.read_before_retry is True

    transport = transport_from_definition(BASE_URL, TOKEN, definition)
    assert transport is not None
    assert transport.base_url == BASE_URL
    assert transport.retry_policy.attempts == policy.attempts


