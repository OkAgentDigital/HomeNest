---
title: "Home Assistant Bridge Contract"
status: draft
last_updated: 2026-04-22T23:26:13+10:00
category: documentation
tags: [ai, assist, home-assistant, iot, ucode3]
description: "**Status:** Active optional v1.5 bridge"
---
# Home Assistant Bridge Contract

**Status:** Active optional v1.5 bridge

---

## Goal
Expose a minimal contract so Home Assistant can discover uDOS services and interact via Wizard.

---

## Wizard Endpoint
`/api/ha/`

## Contract Files
- **Wizard API contract (this doc):** `docs/decisions/HOME-ASSISTANT-BRIDGE.md`
- **Service definition + routes:** `library/home-assistant/bridge.json`
- **uHOME runtime/install companion spec:** `docs/specs/UHOME-v1.5.md`

### Required Routes (v1.5 target)
- `GET /api/ha/status`
  - Returns bridge status and version.
- `GET /api/ha/discover`
  - Returns available uDOS entities/services.
- `POST /api/ha/command`
  - Execute safe uDOS/uHOME controller commands (restricted allowlist).

---

## Response Shape (Example)
```json
{
  "bridge": "udos-ha",
  "version": "0.1.0",
  "status": "ok",
  "entities": [
    {
      "id": "udos.render",
      "type": "service",
      "name": "Render Vault",
      "capabilities": ["render"]
    }
  ]
}
```

---

## Security
- Default: disabled unless explicitly enabled in Wizard config.
- LAN-only by default.
- Admin token required for command execution.
- Explicit allowlist for write/control actions.

---

## Container Link
- Home Assistant container exists at `library/home-assistant/`.
- `library/home-assistant/bridge.json` is the canonical service definition for the Wizard bridge.
- This document explains the uDOS side (Wizard API surface and policy).

## uHOME Controller UX Scope

The bridge is the control plane for uHOME game-controller UX surfaces:
- broadcast source/tuner discovery
- DVR rule control
- ad-processing mode control
- playback target handoff

For v1.5, the bridge is optional Wizard-owned control-plane support. It is not
required for a valid baseline `uHOME` install.

---

## Round 5 pilot contract (`definition` v0.2.0)

`matter/src/home-assistant-bridge-definition.json` moves to `0.2.0` **additively**:
every `uhome.*` allowlist entry and entity stays byte-identical, so the D2
compatibility contract in `D2-NAMING-COMPATIBILITY.md` still holds.

### Transport

| Field | Value |
| --- | --- |
| `transport.kind` | `http-rest` |
| `transport.base_url_env` | `HOMENOOK_HA_URL` |
| `transport.token_env` | `HOMENOOK_HA_TOKEN` |
| `transport.request_timeout_seconds` | `5.0` |
| `transport.verify_tls` | `true` |

The gateway speaks Home Assistant's REST API directly. It owns no Matter fabric:
commissioning, the fabric and device state stay upstream with Home Assistant and
its Matter Server (see `D1-HA-MATTER-OWNERSHIP.md`). The long-lived token is read
from the environment at launch and is never written to the repository, a
schedule, a binding, a log line or an API response.

### One approved light

`devices[]` holds exactly one `light` entry. Until the operator names the real
Matter light, it stays a placeholder:

```json
{
  "id": "pilot-light",
  "entity_id": "light.pilot",
  "domain": "light",
  "approved": false
}
```

`approved: false` is not a default to be flipped by automation. The gateway
refuses any entity that is not both allowlisted by an action and marked
`approved: true`, and the refusal happens before a single transport call.

### Actions

`actions[]` may only name `light.turn_on` and `light.turn_off`, and every
`entities[]` id must also appear in `devices[]`. The commands exposed through
`POST /api/ha/command` are `ha.state.read`, `ha.device.turn_on` and
`ha.device.turn_off`; nothing else may reach a device.

### Acceptance is not confirmation

A `200` from Home Assistant means the service call was **accepted**. It does not
mean the light changed. The gateway records the two separately:

- **acceptance** — the HTTP response: status code, attempt count and timestamp;
- **confirmation** — a bounded state poll proving the entity reports the
  expected state (`on` for `turn_on`, `off` for `turn_off`).

`confirmed` is only `true` when the observed state matches. An accepted call
whose state never matches ends as `outcome: "unconfirmed"` at the deadline; the
gateway never upgrades an acceptance to a success claim.

### Retry bounds

| Bound | Value |
| --- | --- |
| `attempts` | 3 |
| `backoff_ms` | 500, 1000, 2000 |
| `deadline_seconds` | 5.0 |
| `poll_interval_ms` | 500 |
| `read_before_retry` | `true` |

Only connect and timeout failures are retried, and only after a state read — an
uncertain outcome is read back before another call is issued. A `401`/`403` is
never retried: no retry loop may hammer a rejected credential.

### Gate C status

Gate C is **queued**. This contract declares the transport, the allowlist and
the confirmation policy, and it is verified against fixture transports only. No
Home Assistant instance has been reached, no Matter light exists, no device
action has been attempted and no physical change is claimed. The eight-case Gate
C matrix and the latency measurements stay blocked on prerequisites 1–3.

### Routes

| Route | Purpose |
| --- | --- |
| `GET /api/ha/status` | Bridge identity plus an additive reachability observation (`reachable`, `api_version`, `checked_at`, `latency_ms`, `probe_error`) |
| `GET /api/ha/readiness` | Per-prerequisite pilot readiness. `gate_c_status` stays `queued` |
| `GET /api/ha/discover` | Declared uHOME entities (unchanged) |
| `POST /api/ha/command` | `ha.state.read`, `ha.device.turn_on`, `ha.device.turn_off` and the existing `system.*` / `uhome.*` commands |

`503` means the bridge is disabled. `400` means the command or entity is outside
the allowlist, or the device is not approved. The probe behind `/status` and
`/readiness` is cached for five seconds and bounded at 1.5 s, so a dark instance
cannot stall a route.

### Rollback

1. Disable the workflow binding or schedule so no new action is issued.
2. Revoke the Home Assistant token that `HOMENOOK_HA_TOKEN` pointed at.
3. Clear `HOMENOOK_ENABLE_HA` and restart; the `/api/ha` routes are no longer
   mounted and no transport is built.
4. If a light was approved, set `approved` back to `false`.

This repository writes no device state, so a rollback leaves the physical light
exactly as it was.

### Verification status

| Fact | How it is known |
| --- | --- |
| REST transport, retry bounds, token redaction | Fixture-verified with `httpx.MockTransport` |
| Allowlist, approval refusal, acceptance vs confirmation | Fixture-verified with a scripted transport |
| `/api/ha/status` and `/api/ha/readiness` reporting | Verified with Home Assistant absent (`reachable: false`, `200`) |
| Home Assistant reachability | **Never observed** — no instance answered on 28 Nov 2026 |
| Device action or physical change | **Never attempted** |
| Gate C eight-case matrix and latency numbers | **Queued** |
