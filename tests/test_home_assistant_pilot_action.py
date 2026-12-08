"""Pilot light action tests: acceptance recorded apart from confirmation.

Every case uses a scripted fake transport, so no network and no device is
involved. Coroutines are driven with ``asyncio.run`` (no async pytest plugin).
"""

from __future__ import annotations

import asyncio
import json

from uhome_server.config import load_home_assistant_bridge_definition
from uhome_server.services.home_assistant.pilot import (
    OUTCOME_CONFIRMED,
    OUTCOME_REFUSED,
    OUTCOME_UNCONFIRMED,
    REFUSAL_DEVICE_NOT_APPROVED,
    REFUSAL_ENTITY_NOT_ALLOWLISTED,
    PilotLightAction,
)
from uhome_server.services.home_assistant.transport import ServiceCallResult


class FakeClock:
    def __init__(self, start: float = 500.0, step: float = 0.01) -> None:
        self.now = start
        self._step = step

    def __call__(self) -> float:
        self.now += self._step
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeTransport:
    """Scripted transport: successive ``get_state`` answers, one call record."""

    def __init__(
        self,
        states: list[dict | None] | None = None,
        *,
        accepted: bool = True,
        status_code: int | None = 200,
        error: str | None = None,
        attempts: int = 1,
    ) -> None:
        self.states = list(states or [])
        self.accepted = accepted
        self.status_code = status_code
        self.error = error
        self.attempts = attempts
        self.calls: list[tuple[str, str, str | None, dict | None]] = []
        self.state_reads: list[str] = []

    async def get_state(self, entity_id: str):
        self.state_reads.append(entity_id)
        if not self.states:
            return {"entity_id": entity_id, "state": "unavailable"}
        if len(self.states) == 1:
            return self.states[0]
        return self.states.pop(0)

    async def call_service(self, domain, service, entity_id=None, data=None):
        self.calls.append((domain, service, entity_id, data))
        return ServiceCallResult(
            domain=domain,
            service=service,
            entity_id=entity_id,
            accepted=self.accepted,
            status_code=self.status_code,
            error=self.error,
            retryable=not self.accepted,
            attempts=self.attempts,
            started_at="2026-11-28T10:00:00Z",
            finished_at="2026-11-28T10:00:00Z",
            latency_ms=1.5,
        )


def approved_definition() -> dict:
    """The shipped definition with the operator's approval applied."""
    definition = json.loads(json.dumps(load_home_assistant_bridge_definition()))
    definition["devices"][0]["approved"] = True
    return definition


def _action(transport: FakeTransport, definition=None, clock=None):
    resolved_clock = clock or FakeClock()

    async def _sleep(seconds):
        resolved_clock.advance(seconds)

    return PilotLightAction(
        transport,
        definition if definition is not None else approved_definition(),
        clock=resolved_clock,
        sleep=_sleep,
    )


def test_confirmed_action_separates_acceptance_from_confirmation():
    transport = FakeTransport(
        [
            {"entity_id": "light.pilot", "state": "off"},
            {"entity_id": "light.pilot", "state": "off"},
            {"entity_id": "light.pilot", "state": "on"},
        ]
    )
    action = _action(transport)

    record = asyncio.run(action.execute("ha.device.turn_on", idempotency_key="key-1"))

    assert record["outcome"] == OUTCOME_CONFIRMED
    assert record["confirmed"] is True
    assert record["accepted"] is True
    assert record["service"] == "light.turn_on"
    assert record["state_before"]["state"] == "off"
    assert record["state_after"]["state"] == "on"
    assert record["confirmation"]["expected_state"] == "on"
    assert record["confirmation"]["observed_state"] == "on"
    # Two different facts, recorded with two different timestamps.
    assert record["acceptance"]["status_code"] == 200
    assert record["confirmation"]["at_monotonic"] > record["acceptance"]["at_monotonic"]
    assert record["confirmation"]["at"] is not None
    assert len(transport.calls) == 1
    assert transport.calls[0][:3] == ("light", "turn_on", "light.pilot")


def test_unapproved_device_is_refused_without_any_transport_call():
    """The shipped definition keeps the placeholder light unapproved."""
    transport = FakeTransport([{"entity_id": "light.pilot", "state": "off"}])
    action = _action(transport, definition=load_home_assistant_bridge_definition())

    record = asyncio.run(action.execute("ha.device.turn_on"))

    assert record["outcome"] == OUTCOME_REFUSED
    assert record["refused_reason"] == REFUSAL_DEVICE_NOT_APPROVED
    assert record["confirmed"] is False
    assert record["attempts"] == 0
    assert transport.calls == []
    assert transport.state_reads == []


def test_entity_outside_the_allowlist_is_refused_without_any_transport_call():
    transport = FakeTransport([{"entity_id": "light.kitchen", "state": "off"}])
    action = _action(transport)

    record = asyncio.run(action.execute("ha.device.turn_on", "light.kitchen"))

    assert record["outcome"] == OUTCOME_REFUSED
    assert record["refused_reason"] == REFUSAL_ENTITY_NOT_ALLOWLISTED
    assert transport.calls == []
    assert transport.state_reads == []


def test_unavailable_device_is_never_reported_as_success():
    transport = FakeTransport([{"entity_id": "light.pilot", "state": "unavailable"}])
    action = _action(transport)

    record = asyncio.run(action.execute("ha.device.turn_on"))

    assert record["accepted"] is True
    assert record["outcome"] == OUTCOME_UNCONFIRMED
    assert record["confirmed"] is False
    assert record["confirmation"]["confirmed"] is False
    assert record["confirmation"]["observed_state"] == "unavailable"
    # Polling is bounded by the confirmation deadline, not open-ended.
    assert 0 < record["confirmation"]["polls"] <= 12


def test_accepted_call_whose_state_never_matches_ends_unconfirmed_at_the_deadline():
    transport = FakeTransport([{"entity_id": "light.pilot", "state": "off"}])
    clock = FakeClock()
    action = _action(transport, clock=clock)

    record = asyncio.run(action.execute("ha.device.turn_on"))

    assert record["accepted"] is True
    assert record["outcome"] == OUTCOME_UNCONFIRMED
    assert record["confirmed"] is False
    assert record["confirmation"]["at"] is None
    assert record["timings"]["elapsed_ms"] >= 0
    assert clock.now - record["timings"]["started_monotonic"] >= record["confirmation"][
        "deadline_seconds"
    ] - 1.0


def test_rejected_call_is_unconfirmed_and_does_not_poll():
    transport = FakeTransport(
        [{"entity_id": "light.pilot", "state": "off"}],
        accepted=False,
        status_code=503,
        error="HTTP 503: unavailable",
        attempts=3,
    )
    action = _action(transport)

    record = asyncio.run(action.execute("ha.device.turn_on"))

    assert record["accepted"] is False
    assert record["outcome"] == OUTCOME_UNCONFIRMED
    assert record["confirmed"] is False
    assert record["attempts"] == 3
    assert record["acceptance"]["error"] == "HTTP 503: unavailable"
    assert record["confirmation"]["polls"] == 0
    # Only the pre-call read happened; no state poll followed a rejection.
    assert transport.state_reads == ["light.pilot"]


def test_repeated_idempotency_key_replays_the_recorded_result():
    transport = FakeTransport(
        [
            {"entity_id": "light.pilot", "state": "off"},
            {"entity_id": "light.pilot", "state": "on"},
        ]
    )
    action = _action(transport)

    first = asyncio.run(action.execute("ha.device.turn_on", idempotency_key="repeat-me"))
    second = asyncio.run(action.execute("ha.device.turn_on", idempotency_key="repeat-me"))

    assert first["confirmed"] is True
    assert second == first
    assert len(transport.calls) == 1


def test_turn_off_action_confirms_the_off_state():
    transport = FakeTransport(
        [
            {"entity_id": "light.pilot", "state": "on"},
            {"entity_id": "light.pilot", "state": "off"},
        ]
    )
    action = _action(transport)

    record = asyncio.run(action.execute("ha.device.turn_off"))

    assert record["service"] == "light.turn_off"
    assert record["outcome"] == OUTCOME_CONFIRMED
    assert record["confirmation"]["expected_state"] == "off"


def test_action_without_a_device_declaration_is_refused():
    definition = approved_definition()
    definition["devices"] = []
    transport = FakeTransport([{"entity_id": "light.pilot", "state": "off"}])
    action = _action(transport, definition=definition)

    record = asyncio.run(action.execute("ha.device.turn_on"))

    assert record["outcome"] == OUTCOME_REFUSED
    assert transport.calls == []

