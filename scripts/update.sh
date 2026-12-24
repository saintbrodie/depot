#!/usr/bin/env bash
# Backup-first update script for native Linux/macOS Depot installations.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
FRONTEND_DIR="${ROOT_DIR}/frontend"
DATA_DIR="${DEPOT_DATA_DIR:-${ROOT_DIR}/data}"
PY="${BACKEND_DIR}/.venv/bin/python"

if [ ! -x "${PY}" ]; then
  echo "[depot-update] ERROR: Python venv not found at ${PY}. Run ./scripts/setup.sh first." >&2
  exit 1
fi

if [ -f "${DATA_DIR}/depot.db" ]; then
  echo "[depot-update] Step 1/4: Taking pre-update backup..."
  "${ROOT_DIR}/scripts/backup.sh"
else
  echo "[depot-update] Step 1/4: No existing database at ${DATA_DIR}/depot.db; skipping backup."
fi

echo "[depot-update] Step 2/4: Updating Python backend dependencies..."
"${BACKEND_DIR}/.venv/bin/pip" install -r "${BACKEND_DIR}/requirements.txt"

echo "[depot-update] Step 3/4: Updating and rebuilding frontend bundle..."
(
  cd "${FRONTEND_DIR}"
  if [ -f package-lock.json ]; then
    npm ci
  else
    npm install
  fi
  npm run build
)

echo "[depot-update] Step 4/4: Applying database migrations..."
(cd "${BACKEND_DIR}" && "${PY}" -m alembic upgrade head)

echo "[depot-update] Update complete. Restart Depot (e.g. ./scripts/start-prod.sh)."
