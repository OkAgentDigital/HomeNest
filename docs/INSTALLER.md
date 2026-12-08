# HomeNook Installer — verified bundle

**Target:** Linux x86-64 host with a graphical session (Linux Mint Cinnamon reference)
**Status:** active — bundle path first pass; host acceptance outstanding
**Last updated:** 2026-12-08

---

## Overview

The installer consumes a **verified uHOME bundle** and never copies a source
tree. It runs the same five commands a manual or Sonic install runs:

```
verify-bundle -> plan -> stage -> execute-stage -> apply-target
```

- **Bundle** — `uhome-bundle.json` plus per-component `sha256` digests,
  provenance, licence and source URL (see
  [RELEASE-POLICY](./RELEASE-POLICY.md#distribution-artifact-contract-shared-with-sonic))
- **HomeNook API** — `uhome_server` served by uvicorn on port 7890 from
  `/opt/homenook/venv`
- **HomeNook Console** — built Vue 3 SPA served by nginx on port 8080
- **systemd** — `homenook-server.service`

Sonic Home Express remains a separate lane. The bundle contract is shared; the
executor is not duplicated.

---

## Quick Install

```bash
# 1. Product-owned Python environment (gitignored, required by the installer)
UDOS_USE_SHARED_RESOURCES=0 bash scripts/run-uhome-server-checks.sh

# 2. Build the console (needs the sibling uCore token package at build time)
(cd apps/console && npm run build)

# 3. Verify + plan only — no root, nothing written outside the work dir
bash scripts/install.sh --dry-run \
  --bundle-dir /path/to/verified-bundle \
  --probe path/to/probe.json

# 4. Install (requires sudo)
sudo bash scripts/install.sh \
  --bundle-dir /path/to/verified-bundle \
  --probe path/to/probe.json
```

A repository example bundle is a **fixture**: its payloads are README stubs. It
is refused unless you rehearse explicitly:

```bash
bash scripts/install.sh --dry-run --allow-synthetic \
  --bundle-dir examples/installer/bundles/standalone \
  --probe examples/installer/probes/standalone-linux.json
```

---

## What Gets Installed

| Component | Path | Port |
|---|---|---|
| HomeNook root | `/opt/homenook/` | — |
| Bundle components | promoted per the manifest's `install_target` | — |
| Runtime venv | `/opt/homenook/venv/` | — |
| Console (built) | `/opt/homenook/apps/console/dist/` | 8080 (nginx) |
| Server state | `UDOS_HOME=/opt/homenook/state` (unit env) | — |
| systemd unit | `/etc/systemd/system/homenook-server.service` | — |
| nginx site | `/etc/nginx/sites-available/homenook` | — |
| udev rules | `/etc/udev/rules.d/99-uhome.rules` | — |
| System user | `homenook` (no login shell) | — |

The media root is **not** created and never modified by the installer. Point it
at your existing vault with `HOMENOOK_MEDIA_ROOT`.

---

## Customizing the Install

```bash
# Custom user and paths
sudo HOMENOOK_USER=media HOMENOOK_MEDIA_ROOT=/mnt/nas/media \
  bash scripts/install.sh --bundle-dir /srv/bundles/uhome-001 --probe probe.json

# Custom port
sudo HOMENOOK_PORT=9000 bash scripts/install.sh --bundle-dir ... --probe probe.json

# Rehearse without touching the host
bash scripts/install.sh --dry-run --bundle-dir ... --probe probe.json
```

| Variable | Default | Description |
|---|---|---|
| `HOMENOOK_USER` | `homenook` | System service user |
| `HOMENOOK_HOME` | `/opt/homenook` | Install root |
| `HOMENOOK_MEDIA_ROOT` | `/home/homenook/media` | Media vault path (never created here) |
| `HOMENOOK_PORT` | `7890` | API listen port |

| Flag | Effect |
|---|---|
| `--bundle-dir DIR` | Required. Bundle directory containing `uhome-bundle.json` |
| `--probe FILE` | Hardware probe JSON (default: bundled standalone probe) |
| `--allow-synthetic` | Rehearse with a repository fixture bundle |
| `--dry-run` | Verify + plan only; no root needed |
| `--skip-host-wiring` | Stage/promote only; skip venv, systemd, nginx, udev |
| `--work-dir DIR` | Stage/target scratch directory |

---

## Service Management

```bash
# Start / stop / restart
sudo systemctl start homenook-server
sudo systemctl stop homenook-server
sudo systemctl restart homenook-server

# View logs
sudo journalctl -u homenook-server -f
sudo journalctl -u homenook-server -n 50

# Check status
sudo systemctl status homenook-server
```

---

## Uninstalling

```bash
# Remove units, nginx site and udev rules (keeps /opt/homenook and all media)
sudo bash scripts/uninstall.sh

# Full purge — removes /opt/homenook and the homenook user
sudo bash scripts/uninstall.sh --purge
```

nginx is a shared service and is only reloaded, never stopped. Media outside
`/opt/homenook` is never removed, not even with `--purge`. Jellyfin and system
packages are left in place because other services may use them.

---

## Post-Install Configuration

1. **Connect Jellyfin** — Open `http://localhost:8080`, go to Settings, expand "Connect Jellyfin". Enter your Jellyfin URL and API key (get one at Jellyfin Dashboard → API Keys).

2. **Connect Home Assistant** — In Settings, expand "Connect Home Assistant". Enter your HA URL and a long-lived access token (get one at HA Profile → Security → Long-Lived Access Tokens).

3. **Add media** — Drop files into `/home/homenook/media/movies/`, `/tv/`, `/music/`. They'll be picked up by Jellyfin's library scan.

4. **Access from other devices** — The console is available at `http://<your-mint-ip>:8080` on your local network.

---

## Architecture

```
┌─────────────────────────────────────────────────┐
│  Linux host with a graphical session            │
│                                                  │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐       │
│  │ nginx    │  │ HomeNook │  │ Jellyfin │       │
│  │ :8080    │──│ API :7890│──│ :8096    │       │
│  │ (console)│  │          │  │ (bundle) │       │
│  └──────────┘  └──────────┘  └──────────┘       │
│                      │                            │
│               ┌──────┴──────┐                    │
│               │ Home        │                    │
│               │ Assistant   │  optional, separate│
│               │ :8123       │  product/repo      │
│               └─────────────┘                    │
│                                                  │
│  /opt/homenook/            — install root        │
│  /opt/homenook/state/      — UDOS_HOME (unit env)│
│  /mnt/… or /home/homenook/ — media vault (yours) │
└─────────────────────────────────────────────────┘
```

State lives under `UDOS_HOME` (the unit sets `/opt/homenook/state`); nothing is
written to a new directory under `$HOME`.

---

## Troubleshooting

### API server won't start
```bash
sudo journalctl -u homenook-server -n 30
# Common issues:
# - Python not found → ensure python3 is installed
# - Port 7890 in use → set HOMENOOK_PORT to another port
```

### Console shows blank page
```bash
# The installer ships built assets only; source is not installed.
ls /opt/homenook/apps/console/dist/index.html
# If missing, rebuild in a checkout and re-run the installer:
(cd apps/console && npm run build)
sudo bash scripts/install.sh --bundle-dir <bundle> --probe <probe>
```

### Jellyfin not detected
```bash
sudo systemctl status jellyfin
# If not running, start it:
sudo systemctl start jellyfin
```

### Non-Mint OS
The installer no longer probes for a Mint release: it verifies the bundle and
plans against the hardware probe you supply, so any Linux host that satisfies
the probe is installable. Non-Linux hosts cannot be installed (no systemd). For
a development setup see `docs/DEVELOPMENT.md`.
