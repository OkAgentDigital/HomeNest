#!/usr/bin/env bash
# ============================================================================
# HomeNook installer — verified bundle, non-destructive
# ============================================================================
# Consumes a *verified* uHOME bundle through exactly the commands the manual and
# Sonic install paths use:
#
#   verify-bundle -> plan -> stage -> execute-stage -> apply-target
#
# It copies no source tree, needs no sibling checkout, and never creates,
# moves or deletes anything under the media root.
#
# Usage:
#   sudo bash scripts/install.sh --bundle-dir /path/to/bundle --probe probe.json
#   bash scripts/install.sh --dry-run --allow-synthetic \
#        --bundle-dir examples/installer/bundles/standalone \
#        --probe examples/installer/probes/standalone-linux.json
#
# Options:
#   --bundle-dir DIR     Bundle directory containing uhome-bundle.json (required)
#   --probe FILE         Hardware probe JSON (default: the bundled standalone probe)
#   --install-root DIR   Host root to promote into (default: /opt/homenook)
#   --work-dir DIR       Stage/target scratch (default: $TMPDIR/homenook-install)
#   --allow-synthetic    Rehearse with a repository fixture bundle (refused by default)
#   --dry-run            Verify + plan only; writes nothing outside the work dir
#   --skip-host-wiring   Skip venv, systemd, nginx, udev and desktop files
#
# Environment: HOMENOOK_USER, HOMENOOK_HOME, HOMENOOK_MEDIA_ROOT, HOMENOOK_PORT
# ============================================================================

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'
log()  { echo -e "${GREEN}[HomeNook]${NC} $1"; }
warn() { echo -e "${YELLOW}[HomeNook]${NC} $1"; }
err()  { echo -e "${RED}[HomeNook]${NC} $1" >&2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

HOMENOOK_USER="${HOMENOOK_USER:-homenook}"
HOMENOOK_HOME="${HOMENOOK_HOME:-/opt/homenook}"
HOMENOOK_MEDIA_ROOT="${HOMENOOK_MEDIA_ROOT:-/home/${HOMENOOK_USER}/media}"
HOMENOOK_PORT="${HOMENOOK_PORT:-7890}"

BUNDLE_DIR=""
PROBE=""
WORK_DIR="${TMPDIR:-/tmp}/homenook-install"
DRY_RUN=0
ALLOW_SYNTHETIC=0
SKIP_WIRING=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle-dir)      BUNDLE_DIR="${2:?--bundle-dir needs a path}"; shift 2 ;;
    --probe)           PROBE="${2:?--probe needs a path}"; shift 2 ;;
    --install-root)    HOMENOOK_HOME="${2:?--install-root needs a path}"; shift 2 ;;
    --work-dir)        WORK_DIR="${2:?--work-dir needs a path}"; shift 2 ;;
    --allow-synthetic) ALLOW_SYNTHETIC=1; shift ;;
    --dry-run)         DRY_RUN=1; shift ;;
    --skip-host-wiring) SKIP_WIRING=1; shift ;;
    -h|--help)         sed -n '2,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) err "Unknown argument: $1"; exit 2 ;;
  esac
done

if [[ -z "${BUNDLE_DIR}" ]]; then
  err "--bundle-dir is required. The installer consumes a verified bundle; it does not copy a checkout."
  exit 2
fi
if [[ -z "${PROBE}" ]]; then
  PROBE="${REPO_ROOT}/examples/installer/probes/standalone-linux.json"
fi

PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "${PYTHON_BIN}" ]]; then
  err "No product-owned Python environment at ${REPO_ROOT}/.venv."
  err "Create it first: UDOS_USE_SHARED_RESOURCES=0 bash scripts/run-uhome-server-checks.sh"
  exit 1
fi
homenook_cli() { "${PYTHON_BIN}" -m uhome_server.cli installer "$@"; }

STAGE_DIR="${WORK_DIR}/stage"
TARGET_ROOT="${WORK_DIR}/target"
mkdir -p "${WORK_DIR}"

log "HomeNook installer (verified bundle)"
log "  bundle:      ${BUNDLE_DIR}"
log "  probe:       ${PROBE}"
log "  install:     ${HOMENOOK_HOME}"
if [[ -d "${HOMENOOK_MEDIA_ROOT}" ]]; then
  log "  media root:  ${HOMENOOK_MEDIA_ROOT} (existing — left untouched)"
else
  log "  media root:  ${HOMENOOK_MEDIA_ROOT} (absent — this installer does not create it)"
fi

# ── 1. Verify the bundle ───────────────────────────────────────────────────
log "[1/6] Verifying bundle artifacts and provenance..."
VERIFY_ARGS=(verify-bundle --bundle-dir "${BUNDLE_DIR}")
if [[ "${ALLOW_SYNTHETIC}" -eq 0 ]]; then
  VERIFY_ARGS+=(--require-distributable)
fi
if ! verify_out="$(homenook_cli "${VERIFY_ARGS[@]}")"; then
  err "Bundle failed verification:"
  echo "${verify_out}" >&2
  if grep -q '"synthetic": true' <<< "${verify_out}" && [[ "${ALLOW_SYNTHETIC}" -eq 0 ]]; then
    err "This is a synthetic repository fixture. Rehearse with --allow-synthetic; never install it as a release."
  fi
  exit 1
fi
log "  bundle verified"

# ── 2. Plan ────────────────────────────────────────────────────────────────
log "[2/6] Building the install plan..."
PLAN_ARGS=(plan --bundle-dir "${BUNDLE_DIR}" --probe "${PROBE}" --install-root "${HOMENOOK_HOME}")
if [[ "${DRY_RUN}" -eq 1 ]]; then
  PLAN_ARGS+=(--dry-run)
fi
PLAN_JSON="${WORK_DIR}/plan.json"
if ! homenook_cli "${PLAN_ARGS[@]}" --output "${PLAN_JSON}"; then
  err "Install plan is not ready:"
  cat "${PLAN_JSON}" >&2
  exit 1
fi
log "  plan written to ${PLAN_JSON}"

if [[ "${DRY_RUN}" -eq 1 ]]; then
  log ""
  log "Dry run complete. Nothing was staged, promoted or wired."
  log "Planned steps:"
  "${PYTHON_BIN}" - "${PLAN_JSON}" <<'PY'
import json, sys
plan = json.load(open(sys.argv[1]))
for step in plan.get("steps", []):
    print(f"  - [{step['phase']}] {step['action']}: {step['description']}")
PY
  exit 0
fi

if [[ "$(id -u)" -ne 0 ]]; then
  err "A real install requires root (sudo bash scripts/install.sh ...)."
  exit 1
fi

# ── 3. Stage ───────────────────────────────────────────────────────────────
log "[3/6] Staging artifacts..."
rm -rf "${STAGE_DIR}" "${TARGET_ROOT}"
homenook_cli stage --bundle-dir "${BUNDLE_DIR}" --probe "${PROBE}" \
  --stage-dir "${STAGE_DIR}" --install-root "${HOMENOOK_HOME}" >/dev/null
log "  staged at ${STAGE_DIR}"

# ── 4. Execute + promote (non-destructive) ─────────────────────────────────
log "[4/6] Executing and promoting into ${HOMENOOK_HOME}..."
homenook_cli execute-stage --stage-dir "${STAGE_DIR}" --target-root "${TARGET_ROOT}" >/dev/null
homenook_cli apply-target --target-root "${TARGET_ROOT}" --host-root "${HOMENOOK_HOME}" >/dev/null
log "  promoted (apply-target recorded a rollback snapshot)"

if [[ "${SKIP_WIRING}" -eq 1 ]]; then
  log "[5/6] Host wiring skipped (--skip-host-wiring)"
  log "[6/6] Done."
  exit 0
fi

# ── 5. Runtime + console assets ────────────────────────────────────────────
log "[5/6] Installing the runtime and console assets..."
if [[ ! -d "${HOMENOOK_HOME}/venv" ]]; then
  python3 -m venv "${HOMENOOK_HOME}/venv"
  "${HOMENOOK_HOME}/venv/bin/python" -m pip install --quiet --upgrade pip
  "${HOMENOOK_HOME}/venv/bin/python" -m pip install --quiet "${REPO_ROOT}"
fi
log "  runtime at ${HOMENOOK_HOME}/venv"

CONSOLE_DIST="${REPO_ROOT}/apps/console/dist"
install -d "${HOMENOOK_HOME}/apps/console"
if [[ -d "${CONSOLE_DIST}" ]]; then
  rm -rf "${HOMENOOK_HOME}/apps/console/dist"
  cp -a "${CONSOLE_DIST}" "${HOMENOOK_HOME}/apps/console/dist"
  log "  console assets copied from ${CONSOLE_DIST}"
else
  warn "  no built console at ${CONSOLE_DIST}; run (cd apps/console && npm run build) and re-run"
fi

install -d "${HOMENOOK_HOME}/scripts"
if [[ -f "${REPO_ROOT}/scripts/first-run-launch.sh" ]]; then
  cp "${REPO_ROOT}/scripts/first-run-launch.sh" "${HOMENOOK_HOME}/scripts/"
  chmod +x "${HOMENOOK_HOME}/scripts/first-run-launch.sh"
fi


# ── 6. systemd, nginx, udev, desktop ───────────────────────────────────────
log "[6/6] Installing systemd units, nginx site and udev rules..."

if ! id "${HOMENOOK_USER}" &>/dev/null; then
  useradd --system --home-dir "${HOMENOOK_HOME}" --shell /usr/sbin/nologin \
    --comment "HomeNook Service" "${HOMENOOK_USER}"
fi
chown -R "${HOMENOOK_USER}:${HOMENOOK_USER}" "${HOMENOOK_HOME}"

cat > /etc/systemd/system/homenook-server.service << SYSTEMDEOF
[Unit]
Description=HomeNook API Server
After=network.target
Wants=network-online.target

[Service]
Type=simple
User=${HOMENOOK_USER}
WorkingDirectory=${HOMENOOK_HOME}
Environment="PYTHONUNBUFFERED=1"
Environment="UDOS_HOME=${HOMENOOK_HOME}/state"
Environment="UHOME_MEDIA_ROOT=${HOMENOOK_MEDIA_ROOT}"
EnvironmentFile=-${HOMENOOK_HOME}/config/environment.env
ExecStart=${HOMENOOK_HOME}/venv/bin/python -m uvicorn uhome_server.app:app --host 0.0.0.0 --port ${HOMENOOK_PORT}
Restart=on-failure
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
SYSTEMDEOF

cat > /etc/nginx/sites-available/homenook << NGINXEOF
server {
    listen 8080;
    server_name _;

    root ${HOMENOOK_HOME}/apps/console/dist;
    index index.html;

    location / {
        try_files \$uri \$uri/ /index.html;
    }

    location /api/ {
        proxy_pass http://127.0.0.1:${HOMENOOK_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
    }
}
NGINXEOF

ln -sf /etc/nginx/sites-available/homenook /etc/nginx/sites-enabled/homenook

if [[ -f "${REPO_ROOT}/installer/udev/99-uhome.rules" ]]; then
  cp "${REPO_ROOT}/installer/udev/99-uhome.rules" /etc/udev/rules.d/99-uhome.rules
  udevadm control --reload-rules 2>/dev/null || true
  udevadm trigger 2>/dev/null || true
fi

if [[ -f "${REPO_ROOT}/installer/homenook.desktop" && -d /usr/share/applications ]]; then
  cp "${REPO_ROOT}/installer/homenook.desktop" /usr/share/applications/homenook.desktop
fi

systemctl daemon-reload
systemctl enable homenook-server.service
systemctl restart homenook-server.service
# nginx is a shared service: reload it, never restart it for one product.
systemctl reload nginx 2>/dev/null || systemctl start nginx 2>/dev/null || true

log ""
log "Installation complete."
log "  API:     http://localhost:${HOMENOOK_PORT}"
log "  Console: http://localhost:8080 (built assets required)"
log "  Media:   ${HOMENOOK_MEDIA_ROOT} was not modified"
log ""
log "Uninstall: sudo bash ${REPO_ROOT}/scripts/uninstall.sh"

