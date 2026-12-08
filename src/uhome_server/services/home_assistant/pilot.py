"""One allowlisted pilot light action, with acceptance recorded apart from confirmation.

Gate C asks for command acceptance and observed state to be recorded separately.
A ``200`` from Home Assistant only says the call was taken. This module keeps the
two facts apart and never upgrades one into the other:

* ``acceptance`` — what the transport answered (status code, attempts, timing);
* ``confirmation`` — a bounded state poll that proves the entity reports the
  expected state.

An entity that is not both allowlisted by an action **and** marked
``approved: true`` is refused before any transport call is made.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from uhome_server.config import utc_now_iso_z
from uhome_server.services.home_assistant.transport import HomeAssistantTransport

OUTCOME_CONFIRMED = "confirmed"
OUTCOME_UNCONFIRMED = "unconfirmed"
OUTCOME_REFUSED = "refused"

REFUSAL_COMMAND_NOT_ALLOWLISTED = "command_not_allowlisted"
REFUSAL_ENTITY_NOT_ALLOWLISTED = "entity_not_allowlisted"
REFUSAL_DEVICE_NOT_APPROVED = "device_not_approved"
REFUSAL_DEVICE_MISSING = "device_not_declared"


class PilotRefused(ValueError):
    """A device action the definition does not permit. Carries the refusal record."""

    def __init__(self, message: str, record: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.record: dict[str, Any] = record or {}


def _state_summary(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """The part of an entity state the receipt keeps."""
    if not isinstance(state, dict):
        return None
    return {
        "entity_id": state.get("entity_id"),
        "state": state.get("state"),
        "last_changed": state.get("last_changed"),
        "last_updated": state.get("last_updated"),
    }


class PilotLightAction:
    """Issue exactly one allowlisted light call and try to confirm the result."""

    def __init__(
        self,
        transport: HomeAssistantTransport,
        definition: dict[str, Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] | None = None,
        records: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.transport = transport
        self.definition = definition
        self._clock = clock
        self._sleep = sleep or asyncio.sleep
        self._records: dict[str, dict[str, Any]] = records if records is not None else {}
        self.confirmation = definition.get("confirmation") or {}
        self._actions = {
            str(action.get("command")): action
            for action in definition.get("actions", [])
            if isinstance(action, dict) and action.get("command")
        }
        self._devices = {
            str(device.get("entity_id")): device
            for device in definition.get("devices", [])
            if isinstance(device, dict) and device.get("entity_id")
        }

    # ── policy ───────────────────────────────────────────────────────────────

    @property
    def deadline_seconds(self) -> float:
        return float(self.confirmation.get("deadline_seconds", 5.0) or 5.0)

    @property
    def poll_interval_seconds(self) -> float:
        return float(self.confirmation.get("poll_interval_ms", 500) or 500) / 1000.0

    def allowlisted_entities(self) -> set[str]:
        entities: set[str] = set()
        for action in self._actions.values():
            for entity in action.get("entities", []):
                entities.add(str(entity))
        return entities

    def approved_entities(self) -> set[str]:
        return {
            entity_id
            for entity_id, device in self._devices.items()
            if device.get("approved") is True
        }

    def declared_device(self, entity_id: str) -> dict[str, Any] | None:
        return self._devices.get(entity_id)

    # ── refuse ───────────────────────────────────────────────────────────────

    def _refusal(self, command: str, entity_id: str | None, reason: str, detail: str):
        now = self._clock()
        stamp = utc_now_iso_z()
        return {
            "command": command,
            "entity_id": entity_id,
            "service": None,
            "outcome": OUTCOME_REFUSED,
            "confirmed": False,
            "accepted": False,
            "refused_reason": reason,
            "refused_detail": detail,
            "acceptance": None,
            "confirmation": None,
            "state_before": None,
            "state_after": None,
            "attempts": 0,
            "idempotency_key": None,
            "timings": {
                "started_at": stamp,
                "finished_at": stamp,
                "elapsed_ms": 0.0,
                "refused_monotonic": now,
            },
        }

    def _resolve(self, command: str, entity_id: str | None):
        """Return ``(action, entity, refusal)``, with exactly one of the last two set."""
        action = self._actions.get(str(command))
        if action is None:
            return (
                None,
                entity_id,
                self._refusal(
                    command,
                    entity_id,
                    REFUSAL_COMMAND_NOT_ALLOWLISTED,
                    f"{command!r} is not a declared pilot action.",
                ),
            )
        candidates = [str(item) for item in action.get("entities", [])]
        if entity_id is None:
            if len(candidates) != 1:
                return (
                    None,
                    None,
                    self._refusal(
                        command,
                        None,
                        REFUSAL_ENTITY_NOT_ALLOWLISTED,
                        "The action does not name a single entity; pass entity_id.",
                    ),
                )
            entity_id = candidates[0]
        if entity_id not in candidates:
            return (
                None,
                entity_id,
                self._refusal(
                    command,
                    entity_id,
                    REFUSAL_ENTITY_NOT_ALLOWLISTED,
                    f"{entity_id!r} is not allowlisted for {command}.",
                ),
            )
        device = self._devices.get(entity_id)
        if device is None:
            return (
                None,
                entity_id,
                self._refusal(
                    command,
                    entity_id,
                    REFUSAL_DEVICE_MISSING,
                    f"{entity_id!r} has no device declaration.",
                ),
            )
        if device.get("approved") is not True:
            return (
                None,
                entity_id,
                self._refusal(
                    command,
                    entity_id,
                    REFUSAL_DEVICE_NOT_APPROVED,
                    f"{entity_id!r} is declared but not approved by the operator.",
                ),
            )
        return action, entity_id, None

    # ── execute ──────────────────────────────────────────────────────────────

    async def execute(
        self,
        command: str,
        entity_id: str | None = None,
        *,
        idempotency_key: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve, refuse or issue one call, then try to confirm the state."""
        key = str(idempotency_key) if idempotency_key else None
        if key and key in self._records:
            # A repeated key must replay the recorded outcome, not call again.
            return dict(self._records[key])

        action, entity, refusal = self._resolve(command, entity_id)
        if refusal is not None:
            refusal["idempotency_key"] = key
            if key:
                self._records[key] = refusal
            return refusal

        started_at_iso = utc_now_iso_z()
        started = self._clock()
        expected = str((action.get("confirms") or {}).get("state") or "")
        declared_service = str(action.get("service"))
        domain = str(action.get("domain") or declared_service.split(".")[0])
        service_name = (
            declared_service.split(".", 1)[1] if "." in declared_service else declared_service
        )

        state_before = await self.transport.get_state(str(entity))
        call = await self.transport.call_service(domain, service_name, str(entity), data)
        accepted_at = self._clock()

        acceptance = {
            "accepted": call.accepted,
            "status_code": call.status_code,
            "attempts": call.attempts,
            "state_reads": call.state_reads,
            "retryable": call.retryable,
            "error": call.error,
            "latency_ms": round(call.latency_ms, 3),
            "at": call.started_at or started_at_iso,
            "completed_at": call.finished_at or utc_now_iso_z(),
            "at_monotonic": accepted_at,
        }

        state_after = None
        confirmed = False
        confirmed_at = None
        polls = 0
        if call.accepted:
            deadline = started + self.deadline_seconds
            interval = self.poll_interval_seconds
            max_polls = max(1, int(self.deadline_seconds / interval) + 2) if interval > 0 else 1
            while polls < max_polls:
                state_after = await self.transport.get_state(str(entity))
                polls += 1
                if expected and isinstance(state_after, dict):
                    if str(state_after.get("state")) == expected:
                        confirmed = True
                        confirmed_at = self._clock()
                        break
                if self._clock() >= deadline:
                    break
                if interval > 0:
                    await self._sleep(interval)
                if self._clock() >= deadline:
                    break

        finished = self._clock()
        observed = state_after.get("state") if isinstance(state_after, dict) else None
        record: dict[str, Any] = {
            "command": command,
            "entity_id": entity,
            "service": f"{domain}.{service_name}",
            "outcome": OUTCOME_CONFIRMED if confirmed else OUTCOME_UNCONFIRMED,
            "confirmed": confirmed,
            "accepted": call.accepted,
            "refused_reason": None,
            "refused_detail": None,
            "acceptance": acceptance,
            "confirmation": {
                "confirmed": confirmed,
                "expected_state": expected or None,
                "observed_state": observed,
                "polls": polls,
                "deadline_seconds": self.deadline_seconds,
                "at": utc_now_iso_z() if confirmed else None,
                "at_monotonic": confirmed_at,
            },
            "state_before": _state_summary(state_before),
            "state_after": _state_summary(state_after),
            "attempts": call.attempts,
            "idempotency_key": key,
            "timings": {
                "started_at": started_at_iso,
                "finished_at": utc_now_iso_z(),
                "elapsed_ms": round(max(0.0, (finished - started) * 1000.0), 3),
                "started_monotonic": started,
                "finished_monotonic": finished,
            },
        }
        if key:
            self._records[key] = record
        return record


