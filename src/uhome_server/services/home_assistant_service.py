"""Standalone Home Assistant bridge service."""

from __future__ import annotations

import time
from typing import Any

from uhome_server.config import (
    JSONConfigStore,
    RuntimeSettings,
    get_logger,
    get_runtime_settings,
    load_home_assistant_bridge_definition,
    resolve_ha_bridge_enabled,
)
from uhome_server.services.home_assistant.pilot import (
    OUTCOME_REFUSED,
    PilotLightAction,
    PilotRefused,
)
from uhome_server.services.home_assistant.transport import (
    HomeAssistantTransport,
    ProbeResult,
    transport_from_definition,
)

logger = get_logger("ha-service")

#: Readiness probe results are cached; two consecutive route calls must not each
#: reach the instance.
PROBE_TTL_SECONDS = 5.0

#: Gate C prerequisites this repository can answer for itself. The matrix run and
#: the latency measurements stay with the operator.
PILOT_PREREQUISITES = (
    "bridge_enabled",
    "ha_url_configured",
    "token_configured",
    "ha_reachable",
    "approved_light_declared",
    "pilot_actions_allowlisted",
)

PILOT_ACTIONS = ("ha.device.turn_on", "ha.device.turn_off")


class HomeAssistantService:
    """uHOME server ↔ Home Assistant bridge service."""

    def __init__(
        self,
        config: JSONConfigStore | None = None,
        *,
        definition: dict[str, Any] | None = None,
        transport: HomeAssistantTransport | None = None,
        settings: RuntimeSettings | None = None,
    ):
        self.config = config or JSONConfigStore()
        self.definition = (
            definition if definition is not None else load_home_assistant_bridge_definition()
        )
        self._transport = transport
        self._settings = settings
        self._probe_cache: dict[str, Any] | None = None
        self._probe_cached_at = 0.0
        self._records: dict[str, dict[str, Any]] = {}

    def _bridge_name(self) -> str:
        return str(self.definition.get("bridge", "uhome-ha"))

    def _bridge_version(self) -> str:
        return str(self.definition.get("version", "0.1.0"))

    def _command_allowlist(self) -> set[str]:
        allowlist = self.definition.get("command_allowlist", [])
        return {item for item in allowlist if isinstance(item, str)}

    def _entities(self) -> list[dict[str, Any]]:
        entities = self.definition.get("entities", [])
        return [item for item in entities if isinstance(item, dict)]

    def is_enabled(self) -> bool:
        # ``HOMENOOK_ENABLE_HA`` mounts the routes in ``app.py``, so it must also
        # make the service report itself enabled. ``HA_BRIDGE_ENABLED`` and the
        # stored ``ha_bridge_enabled`` key stay supported.
        if resolve_ha_bridge_enabled():
            return True
        return bool(self.config.get("ha_bridge_enabled", False))

    # ── settings and transport ───────────────────────────────────────────────

    def runtime_settings(self) -> RuntimeSettings:
        if self._settings is None:
            self._settings = get_runtime_settings()
        return self._settings

    def _devices(self) -> list[dict[str, Any]]:
        devices = self.definition.get("devices", [])
        return [item for item in devices if isinstance(item, dict)]

    def approved_entities(self) -> list[str]:
        return [
            str(device.get("entity_id"))
            for device in self._devices()
            if device.get("approved") is True and device.get("entity_id")
        ]

    def transport(self) -> HomeAssistantTransport | None:
        """The configured transport, or ``None`` when no instance is configured."""
        if self._transport is not None:
            return self._transport
        settings = self.runtime_settings()
        self._transport = transport_from_definition(
            settings.ha_url, settings.ha_token, self.definition
        )
        return self._transport

    def pilot_action(self) -> PilotLightAction | None:
        transport = self.transport()
        if transport is None:
            return None
        return PilotLightAction(transport, self.definition, records=self._records)

    # ── status ───────────────────────────────────────────────────────────────

    def status(self, probe: dict[str, Any] | None = None) -> dict[str, Any]:
        """Bridge status. ``probe`` carries the bounded reachability observation.

        The response stays additive: every key that existed before is still here,
        and ``enabled`` is no longer mistaken for reachability.
        """
        enabled = self.is_enabled()
        settings = self.runtime_settings()
        observation = probe or {}
        return {
            "bridge": self._bridge_name(),
            "version": self._bridge_version(),
            "status": "ok" if enabled else "disabled",
            "enabled": enabled,
            "command_allowlist_size": len(self._command_allowlist()),
            "ha_url_configured": bool(settings.ha_url),
            "token_configured": bool(settings.ha_token),
            "reachable": bool(observation.get("reachable", False)),
            "api_version": observation.get("api_version"),
            "checked_at": observation.get("checked_at"),
            "latency_ms": observation.get("latency_ms"),
            "probe_error": observation.get("error"),
            "approved_pilot_entities": self.approved_entities(),
        }

    async def probe(self, *, force: bool = False) -> dict[str, Any]:
        """Bounded, TTL-cached reachability read. Never raises."""
        now = time.monotonic()
        if (
            not force
            and self._probe_cache is not None
            and (now - self._probe_cached_at) < PROBE_TTL_SECONDS
        ):
            return dict(self._probe_cache)

        transport = self.transport()
        if transport is None:
            observation = ProbeResult(
                reachable=False,
                error="HOMENOOK_HA_URL is not configured.",
                checked_at=self._now_iso(),
            ).to_dict()
        else:
            try:
                observation = (await transport.probe()).to_dict()
            except Exception as exc:  # pragma: no cover - probe must never raise
                logger.info("home assistant probe failed: %s", exc)
                observation = ProbeResult(
                    reachable=False,
                    error=type(exc).__name__,
                    checked_at=self._now_iso(),
                ).to_dict()

        self._probe_cache = observation
        self._probe_cached_at = time.monotonic()
        return dict(observation)

    async def readiness(self, *, probe: dict[str, Any] | None = None) -> dict[str, Any]:
        """Per-prerequisite pilot readiness. Permission to try, not proof it worked."""
        observation = probe if probe is not None else await self.probe()
        allowlist = self._command_allowlist()
        approved = self.approved_entities()
        prerequisites = {
            "bridge_enabled": self.is_enabled(),
            "ha_url_configured": bool(self.runtime_settings().ha_url),
            "token_configured": bool(self.runtime_settings().ha_token),
            "ha_reachable": bool(observation.get("reachable", False)),
            "approved_light_declared": bool(approved),
            "pilot_actions_allowlisted": all(action in allowlist for action in PILOT_ACTIONS),
        }
        blocking = [name for name in PILOT_PREREQUISITES if not prerequisites[name]]
        return {
            "ready": not blocking,
            "prerequisites": prerequisites,
            "blocking": blocking,
            "approved_entity_id": approved[0] if approved else None,
            "reachable": prerequisites["ha_reachable"],
            "api_version": observation.get("api_version"),
            "checked_at": observation.get("checked_at"),
            "latency_ms": observation.get("latency_ms"),
            "probe_error": observation.get("error"),
            # Nothing here runs the Gate C matrix, so it cannot be reported done.
            "gate_c_status": "queued",
            "gate_c_note": (
                "Readiness only. The eight-case Gate C matrix, the latency "
                "measurements and the physical light remain with the operator."
            ),
        }

    def _now_iso(self) -> str:
        from uhome_server.config import utc_now_iso_z

        return utc_now_iso_z()

    def discover(self) -> dict[str, Any]:
        entities = self._entities()
        return {
            "bridge": self._bridge_name(),
            "version": self._bridge_version(),
            "entity_count": len(entities),
            "entities": entities,
        }

    def execute_command(self, command: str, params: dict[str, Any]) -> dict[str, Any]:
        command_allowlist = self._command_allowlist()
        if command not in command_allowlist:
            raise ValueError(f"Command not in allowlist: {command!r}")

        if command == "system.info":
            return {"command": "system.info", "result": {"bridge_version": self._bridge_version()}}
        if command == "system.capabilities":
            return {
                "command": "system.capabilities",
                "result": {"allowlist": sorted(command_allowlist)},
            }
        if command.startswith("uhome."):
            from uhome_server.services.uhome_command_handlers import dispatch

            try:
                return dispatch(command, params)
            except KeyError:
                return {
                    "command": command,
                    "status": "unimplemented",
                    "note": f"Handler for {command!r} not yet wired.",
                    "params": params,
                }
        raise ValueError(f"Unhandled allowlisted command: {command!r}")

    # ── async device path ────────────────────────────────────────────────────

    async def execute_async(self, command: str, params: dict[str, Any]) -> dict[str, Any]:
        """The route path: device commands go through the pilot, the rest stay sync."""
        command_allowlist = self._command_allowlist()
        if command not in command_allowlist:
            raise ValueError(f"Command not in allowlist: {command!r}")
        if not command.startswith("ha."):
            return self.execute_command(command, params)
        return await self._execute_ha(command, params)

    async def _execute_ha(self, command: str, params: dict[str, Any]) -> dict[str, Any]:
        transport = self.transport()
        if transport is None:
            raise ValueError(
                "Home Assistant transport is not configured; set HOMENOOK_HA_URL "
                "and HOMENOOK_HA_TOKEN."
            )
        action = self.pilot_action()
        assert action is not None  # transport presence guarantees it

        entity_id = params.get("entity_id")
        if command == "ha.state.read":
            target = str(entity_id) if entity_id else None
            if target is None:
                allowlisted = sorted(action.allowlisted_entities())
                if len(allowlisted) != 1:
                    raise ValueError(
                        "ha.state.read needs entity_id; the definition allowlists "
                        f"{len(allowlisted)} entities."
                    )
                target = allowlisted[0]
            if target not in action.allowlisted_entities():
                raise ValueError(f"Entity not in allowlist: {target!r}")
            state = await transport.get_state(target)
            return {
                "command": command,
                "entity_id": target,
                "reachable": state is not None,
                "state": state,
            }

        record = await action.execute(
            command,
            str(entity_id) if entity_id else None,
            idempotency_key=params.get("idempotency_key"),
            data=params.get("data") if isinstance(params.get("data"), dict) else None,
        )
        if record.get("outcome") == OUTCOME_REFUSED:
            raise PilotRefused(
                str(record.get("refused_detail") or "Device action refused."), record=record
            )
        return record


_ha_service: HomeAssistantService | None = None


def get_ha_service() -> HomeAssistantService:
    """The process-wide service, so the probe TTL and idempotency survive a request."""
    global _ha_service
    if _ha_service is None:
        _ha_service = HomeAssistantService()
    return _ha_service


def reset_ha_service() -> None:
    """Drop the cached service (used by tests and by a settings change)."""
    global _ha_service
    _ha_service = None
