# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Versioning:** `pyproject.toml` is the single source of truth for the
> installable `uhome-server` package; the runtime reads the same value from the
> installed distribution metadata. The repo-root `VERSION` file mirrors it.

## [Unreleased]

### Added

- Home Assistant gateway pilot contract (round 5): `matter/src/home-assistant-bridge-definition.json`
  is now `0.2.0` and declares an `http-rest` transport, exactly one `light`
  device, two entity-scoped actions (`ha.device.turn_on`, `ha.device.turn_off`)
  and a bounded confirmation policy (3 attempts, 500/1000/2000 ms backoff, 5 s
  deadline, state read before retry). Every existing `uhome.*` allowlist entry and
  entity is unchanged (D2 compatibility).
- `uhome_server.services.home_assistant.transport`: bounded REST transport
  (`httpx`) with token redaction, retries limited to connect/timeout failures,
  a state read before each retry and a 1.5 s readiness probe that never raises.
- `uhome_server.services.home_assistant.pilot`: one allowlisted light action that
  refuses any entity which is not both allowlisted and operator-approved before
  touching the transport, then records acceptance and confirmation separately.
  An accepted call whose state never matches ends as `unconfirmed`.
- `GET /api/ha/readiness`: per-prerequisite pilot readiness behind a TTL-cached
  probe, reporting `gate_c_status: "queued"` because no matrix has been run.
- `HOMENOOK_HA_URL` and `HOMENOOK_HA_TOKEN` in `docs/ENVIRONMENT-CONFIGURATION.md`
  and `config/environment.example.env`.

### Changed

- `HOMENOOK_ENABLE_HA` now enables the bridge service, not just the mounted routes,
  so `HOMENOOK_ENABLE_HA=1` alone can no longer produce `/api/ha` routes that
  report `disabled`. `HA_BRIDGE_ENABLED` and the stored `ha_bridge_enabled` key
  still work.
- `GET /api/ha/status` reports HA reachability (`reachable`, `api_version`,
  `checked_at`, `latency_ms`) instead of echoing enablement. The change is
  additive; every previous key is still present.

### Fixed

- Naming audit closed: the console CSS override comment still used the retired
  product spelling and now reads `HomeNook`, and the package description and
  keywords name `homenook`. The release gate asserts `homenook --version` before
  the deprecated `uhome` alias. The alias and migration contract for the `uhome`
  namespace is recorded in `docs/decisions/D2-NAMING-COMPATIBILITY.md` and
  carried into the next round.

## [0.1.0] - 2026-11-25

First published release, published from `main` as HomeNook v0.1.0. Earlier
product lines were never released from this repository; their notes remain in
git history.

### Added

- FastAPI server (`uhome_server.app`) covering health, dashboard, household,
  channels, playback, library, launcher, client, platform, containers, network,
  runtime and USX routes, plus the server-rendered thin kiosk pages.
- Thin kiosk UI for home, media and automation, shipped as package data
  (`uhome_server/templates/thin`, `uhome_server/static/thin`) so an installed
  wheel renders the pages without a source checkout.
- `homenook` operator CLI with `launcher`, `installer`, `backup`, `contracts` and
  `migrate` subcommands, `homenook-launcher` and `homenook-installer` entry
  points, and `homenook --version`.
- Installer lane: bundle manifest and checksum helpers, preflight, plan, staging,
  execute, apply, verify, promotion and rollback commands, with Linux and Sonic
  asset adapters.
- Shared contract assets for sync records and the network policy, checked in with
  JSON Schema companions.
- Job queue, rules engine, household, channel, client-capability, cluster,
  playback and Home Assistant services.
- Backup and restore, sync stores, and the wizard-to-kiosk migration.

### Changed

- The version is stated once in `pyproject.toml`; `__version__`, the wheel
  metadata, the FastAPI version and `homenook --version` all report it.
- `uhome` is kept as the short form for the package, module and CLI aliases
  alongside the `homenook` command names.

### Release engineering

- Publishing is a GitHub Release from a `v*.*.*` tag. The workflow refuses to
  publish unless the tag and `project.version` agree, runs `twine check --strict`,
  installs the wheel outside the checkout to assert `homenook --version` and
  render the thin home page, then attaches the wheel and sdist.
- PyPI is not configured; enabling it requires `PYPI_API_TOKEN` or trusted
  publishing. See `docs/RELEASE-POLICY.md`.
