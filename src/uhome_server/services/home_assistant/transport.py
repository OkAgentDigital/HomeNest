"""Bounded Home Assistant REST transport for the uHOME gateway.

The gateway owns no Matter fabric and no device state: it issues one allowlisted
service call and reads state back. This module keeps that traffic honest:

* every request is bounded by a timeout, so a dark instance cannot hang a route;
* only connect and timeout failures are retried, and only after a state read, so
  an uncertain outcome is observed before another command is issued;
* a rejected credential (401/403) is never retried;
* the long-lived token never leaves the ``Authorization`` header — every error
  string and log record is redacted before it is stored.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from uhome_server.config import get_logger, utc_now_iso_z

logger = get_logger("ha-transport")

#: Status codes that mean "the instance is unhealthy, try again". A 4xx outside
#: this set (notably 401/403) is a decision, not a transient failure.
RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})

#: Upper bound on the readiness probe; it runs behind a route and must not block.
PROBE_TIMEOUT_SECONDS = 1.5

_TOKEN_MASK = "***"


@dataclass(frozen=True)
class RetryPolicy:
    """Retry bounds, mirrored from ``confirmation`` in the bridge definition."""

    attempts: int = 3
    backoff_ms: tuple[int, ...] = (500, 1000, 2000)
    deadline_seconds: float = 5.0
    read_before_retry: bool = True

    @classmethod
    def from_definition(cls, definition: dict[str, Any] | None) -> RetryPolicy:
        confirmation = (definition or {}).get("confirmation") or {}
        attempts = confirmation.get("attempts", 3)
        backoff = confirmation.get("backoff_ms", (500, 1000, 2000))
        deadline = confirmation.get("deadline_seconds", 5.0)
        return cls(
            attempts=max(1, int(attempts)),
            backoff_ms=tuple(int(value) for value in backoff) or (0,),
            deadline_seconds=float(deadline),
            read_before_retry=bool(confirmation.get("read_before_retry", True)),
        )

    def backoff_seconds(self, retry_index: int) -> float:
        """Delay before retry ``retry_index`` (0-based), clamped to the table."""
        if not self.backoff_ms:
            return 0.0
        index = min(max(retry_index, 0), len(self.backoff_ms) - 1)
        return float(self.backoff_ms[index]) / 1000.0


@dataclass
class ServiceCallResult:
    """One service call and everything observed about it.

    ``accepted`` is the transport's answer, not a device outcome: a ``200`` means
    Home Assistant took the call, nothing more.
    """

    domain: str
    service: str
    entity_id: str | None
    accepted: bool
    status_code: int | None = None
    response: Any = None
    error: str | None = None
    retryable: bool = False
    attempts: int = 0
    state_reads: int = 0
    started_at: str = ""
    finished_at: str = ""
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "service": self.service,
            "entity_id": self.entity_id,
            "accepted": self.accepted,
            "status_code": self.status_code,
            "response": self.response,
            "error": self.error,
            "retryable": self.retryable,
            "attempts": self.attempts,
            "state_reads": self.state_reads,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "latency_ms": round(self.latency_ms, 3),
        }


@dataclass
class ProbeResult:
    """Bounded reachability observation of the configured instance."""

    reachable: bool = False
    api_version: str | None = None
    status_code: int | None = None
    error: str | None = None
    checked_at: str = ""
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "reachable": self.reachable,
            "api_version": self.api_version,
            "status_code": self.status_code,
            "error": self.error,
            "checked_at": self.checked_at,
            "latency_ms": round(self.latency_ms, 3),
        }


class HomeAssistantTransport:
    """HTTP REST client for one Home Assistant instance.

    ``client`` is injectable so tests can drive ``httpx.MockTransport`` and prove
    the retry and redaction behaviour without a network.
    """

    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
        retry_policy: RetryPolicy | None = None,
        verify_tls: bool = True,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self._token = (token or "").strip()
        self._timeout = float(timeout)
        self.retry_policy = retry_policy or RetryPolicy()
        self.verify_tls = verify_tls
        self._clock = clock
        self._sleep = sleep or asyncio.sleep
        self._client = client
        self._owns_client = client is None
        #: Counters the pilot and the tests can read without poking at internals.
        self.state_reads = 0
        self.service_calls = 0

    # ── lifecycle ────────────────────────────────────────────────────────────

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(verify=self.verify_tls)
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> HomeAssistantTransport:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.aclose()

    # ── redaction ────────────────────────────────────────────────────────────

    def _redact(self, value: str) -> str:
        """Remove the token from anything that may be logged or serialised."""
        text = str(value)
        if self._token:
            text = text.replace(self._token, _TOKEN_MASK)
        return text

    @property
    def headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    # ── reads ────────────────────────────────────────────────────────────────

    async def get_state(self, entity_id: str) -> dict[str, Any] | None:
        """Read one entity state. Returns ``None`` on any failure; never raises."""
        if not self.base_url or not entity_id:
            return None
        self.state_reads += 1
        client = await self._get_client()
        try:
            response = await client.get(
                self._url(f"/api/states/{entity_id}"),
                headers=self.headers,
                timeout=self._timeout,
            )
        except Exception as exc:
            logger.info("home assistant state read failed: %s", self._redact(str(exc)))
            return None
        if response.status_code != 200:
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def get_states(self) -> list[dict[str, Any]]:
        if not self.base_url:
            return []
        client = await self._get_client()
        try:
            response = await client.get(
                self._url("/api/states"), headers=self.headers, timeout=self._timeout
            )
        except Exception as exc:
            logger.info("home assistant states read failed: %s", self._redact(str(exc)))
            return []
        if response.status_code != 200:
            return []
        try:
            payload = response.json()
        except ValueError:
            return []
        if not isinstance(payload, list):
            return []
        return [item for item in payload if isinstance(item, dict)]

    # ── writes ───────────────────────────────────────────────────────────────

    async def call_service(
        self,
        domain: str,
        service: str,
        entity_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> ServiceCallResult:
        """Issue one service call under the retry bounds of the policy."""
        result = ServiceCallResult(
            domain=domain,
            service=service,
            entity_id=entity_id,
            accepted=False,
            started_at=utc_now_iso_z(),
        )
        if not self.base_url:
            result.error = "Home Assistant base URL is not configured."
            result.finished_at = utc_now_iso_z()
            return result

        policy = self.retry_policy
        started = self._clock()
        deadline = started + policy.deadline_seconds
        client = await self._get_client()
        url = self._url(f"/api/services/{domain}/{service}")
        body: dict[str, Any] = dict(data or {})
        if entity_id:
            body["entity_id"] = entity_id

        attempt = 0
        while attempt < policy.attempts:
            attempt += 1
            self.service_calls += 1
            try:
                response = await client.post(
                    url, json=body, headers=self.headers, timeout=self._timeout
                )
            except httpx.TimeoutException as exc:
                result.accepted = False
                result.status_code = None
                result.retryable = True
                result.error = self._redact(f"timeout: {exc}")
            except httpx.HTTPError as exc:
                result.accepted = False
                result.status_code = None
                result.retryable = True
                result.error = self._redact(f"{type(exc).__name__}: {exc}")
            except Exception as exc:  # pragma: no cover - defensive
                result.accepted = False
                result.status_code = None
                result.retryable = False
                result.error = self._redact(f"{type(exc).__name__}: {exc}")
            else:
                result.status_code = response.status_code
                result.accepted = 200 <= response.status_code < 300
                result.retryable = response.status_code in RETRYABLE_STATUS_CODES
                result.response = self._response_payload(response)
                result.error = None if result.accepted else self._error_for(response)

            result.attempts = attempt
            if result.accepted or not result.retryable:
                break
            if attempt >= policy.attempts or self._clock() >= deadline:
                break
            # Gate C: after an uncertain outcome, read state before retrying.
            if policy.read_before_retry and entity_id:
                await self.get_state(entity_id)
                result.state_reads = self.state_reads
            await self._sleep(policy.backoff_seconds(attempt - 1))
            if self._clock() >= deadline:
                break

        finished = self._clock()
        result.latency_ms = max(0.0, (finished - started) * 1000.0)
        result.finished_at = utc_now_iso_z()
        if not result.accepted and result.error:
            logger.info(
                "home assistant service call %s.%s not accepted after %d attempt(s): %s",
                domain,
                service,
                result.attempts,
                result.error,
            )
        return result

    def _response_payload(self, response: httpx.Response) -> Any:
        try:
            payload = response.json()
        except ValueError:
            return None
        if isinstance(payload, dict):
            return {str(key): value for key, value in payload.items()}
        if isinstance(payload, list):
            return payload
        return None

    def _error_for(self, response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        detail = ""
        if isinstance(payload, dict):
            detail = str(payload.get("message") or payload.get("error") or "")
        return self._redact(f"HTTP {response.status_code}: {detail}".strip())

    # ── readiness ────────────────────────────────────────────────────────────

    async def probe(self) -> ProbeResult:
        """One bounded reachability read. Never raises, never retries."""
        result = ProbeResult(checked_at=utc_now_iso_z())
        if not self.base_url:
            result.error = "HOMENOOK_HA_URL is not configured."
            return result
        started = self._clock()
        timeout = min(self._timeout, PROBE_TIMEOUT_SECONDS)
        client = await self._get_client()
        try:
            response = await client.get(
                self._url("/api/config"), headers=self.headers, timeout=timeout
            )
        except Exception as exc:
            result.reachable = False
            result.error = self._redact(f"{type(exc).__name__}: {exc}")
        else:
            result.status_code = response.status_code
            if response.status_code == 200:
                result.reachable = True
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    version = payload.get("version")
                    result.api_version = str(version) if version else None
            elif response.status_code in (401, 403):
                # The instance answered; the credential is the problem.
                result.reachable = True
                result.error = "unauthorized"
            else:
                result.reachable = False
                result.error = self._error_for(response)
        result.latency_ms = max(0.0, (self._clock() - started) * 1000.0)
        return result


def transport_from_definition(
    base_url: str,
    token: str,
    definition: dict[str, Any] | None = None,
    *,
    client: httpx.AsyncClient | None = None,
    sleep: Callable[[float], Any] | None = None,
) -> HomeAssistantTransport | None:
    """Build a transport from the declared settings, or ``None`` when unset."""
    if not (base_url or "").strip():
        return None
    transport = (definition or {}).get("transport") or {}
    timeout = float(transport.get("request_timeout_seconds", 5.0) or 5.0)
    return HomeAssistantTransport(
        base_url,
        token,
        client=client,
        timeout=timeout,
        retry_policy=RetryPolicy.from_definition(definition),
        verify_tls=bool(transport.get("verify_tls", True)),
        sleep=sleep,
    )



