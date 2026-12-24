#!/usr/bin/env bash
# Start Depot backend (FastAPI --reload) and frontend (Vite HMR) for native Linux/macOS development.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
FRONTEND_DIR="${ROOT_DIR}/frontend"
PY="${BACKEND_DIR}/.venv/bin/python"
PORT="${DEPOT_PORT:-8000}"
HOST="${DEPOT_HOST:-127.0.0.1}"

if [ ! -x "${PY}" ]; then
  echo "[depot-dev] ERROR: Python venv not found at ${PY}. Run ./scripts/setup.sh first." >&2
  exit 1
fi

# shellcheck source=scripts/banner.sh
source "${ROOT_DIR}/scripts/banner.sh"
depot_print_banner "DEVELOPMENT"

BACKEND_PID=""
FRONTEND_PID=""

cleanup() {
  echo ""
  echo "[depot-dev] Shutting down dev servers..."
  if [ -n "${BACKEND_PID}" ] && kill -0 "${BACKEND_PID}" 2>/dev/null; then
    kill "${BACKEND_PID}" 2>/dev/null || true
  fi
  if [ -n "${FRONTEND_PID}" ] && kill -0 "${FRONTEND_PID}" 2>/dev/null; then
    kill "${FRONTEND_PID}" 2>/dev/null || true
  fi
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

echo "[depot-dev] Starting backend on http://${HOST}:${PORT} ..."
(
  cd "${BACKEND_DIR}"
  exec "${PY}" -m uvicorn app.main:app --host "${HOST}" --port "${PORT}" --reload
) &
BACKEND_PID=$!

echo "[depot-dev] Starting frontend Vite dev server on http://127.0.0.1:5173 ..."
(
  cd "${FRONTEND_DIR}"
  exec npm run dev
) &
FRONTEND_PID=$!

wait "${BACKEND_PID}" "${FRONTEND_PID}"
