#!/usr/bin/env bash
# Unified launcher for Depot on native Linux and macOS (including Apple Silicon).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
FRONTEND_DIR="${ROOT_DIR}/frontend"
PY="${BACKEND_DIR}/.venv/bin/python"

DEV_MODE=0
REBUILD_FRONTEND=0
NO_BANNER=0
BIND_HOST=""
PORT=""
EXPOSE_LAN=0
LAUNCHER_ARGS=()

usage() {
  cat <<'EOF'
Usage: ./scripts/start.sh [options]

Options:
  --dev               Start FastAPI (--reload) + Vite HMR dev server
  --host HOST         Explicit initial bind host override
  --port PORT         Explicit initial HTTP port override
  --expose-lan        Start bound to 0.0.0.0 for LAN access (production mode)
  --rebuild-frontend  Rebuild frontend/dist before starting (production mode)
  --no-banner         Suppress the colored ASCII wordmark banner
  -h, --help          Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dev) DEV_MODE=1; shift ;;
    --host) BIND_HOST="$2"; LAUNCHER_ARGS+=("--host" "$2"); shift 2 ;;
    --port) PORT="$2"; LAUNCHER_ARGS+=("--port" "$2"); shift 2 ;;
    --expose-lan) EXPOSE_LAN=1; LAUNCHER_ARGS+=("--expose-lan"); shift ;;
    --rebuild-frontend) REBUILD_FRONTEND=1; shift ;;
    --no-banner) NO_BANNER=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[depot-start] Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

# shellcheck source=scripts/banner.sh
source "${ROOT_DIR}/scripts/banner.sh"
if [ "${NO_BANNER}" -eq 0 ]; then
  if [ "${DEV_MODE}" -eq 1 ]; then
    depot_print_banner "DEVELOPMENT"
  elif [ "${EXPOSE_LAN}" -eq 1 ]; then
    depot_print_banner "PRODUCTION :: LAN"
  else
    depot_print_banner "PRODUCTION"
  fi
fi

if [ ! -x "${PY}" ]; then
  echo "[depot-start] ERROR: Python venv not found at ${PY}. Run ./scripts/install.sh first." >&2
  exit 1
fi
if ! "${PY}" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
  BAD_VER="$("${PY}" --version 2>&1 || echo "unknown")"
  echo "[depot-start] ERROR: Backend virtualenv uses ${BAD_VER}, but Depot requires Python 3.11+. Run ./scripts/install.sh to recreate it automatically." >&2
  exit 1
fi

if [ "${DEV_MODE}" -eq 1 ]; then
  API_HOST="${BIND_HOST:-${DEPOT_HOST:-127.0.0.1}}"
  API_PORT="${PORT:-${DEPOT_PORT:-8000}}"
  BACKEND_PID=""
  FRONTEND_PID=""

  cleanup() {
    echo ""
    echo "[depot-start] Shutting down dev servers..."
    if [ -n "${BACKEND_PID}" ] && kill -0 "${BACKEND_PID}" 2>/dev/null; then
      kill "${BACKEND_PID}" 2>/dev/null || true
    fi
    if [ -n "${FRONTEND_PID}" ] && kill -0 "${FRONTEND_PID}" 2>/dev/null; then
      kill "${FRONTEND_PID}" 2>/dev/null || true
    fi
    wait 2>/dev/null || true
  }
  trap cleanup INT TERM EXIT

  echo "  Backend API:   http://${API_HOST}:${API_PORT}"
  echo "  Frontend UI:   http://127.0.0.1:5173"
  echo ""

  (
    cd "${BACKEND_DIR}"
    exec "${PY}" -m uvicorn app.main:app --host "${API_HOST}" --port "${API_PORT}" --reload
  ) &
  BACKEND_PID=$!

  (
    cd "${FRONTEND_DIR}"
    exec npm run dev
  ) &
  FRONTEND_PID=$!

  wait "${BACKEND_PID}" "${FRONTEND_PID}"
  exit 0
fi

if [ "${REBUILD_FRONTEND}" -eq 1 ] || [ ! -f "${FRONTEND_DIR}/dist/index.html" ]; then
  echo "[depot-start] Building production frontend bundle..."
  (cd "${FRONTEND_DIR}" && npm run build)
fi

echo "[depot-start] Applying database migrations..."
(cd "${BACKEND_DIR}" && "${PY}" -m alembic upgrade head)

echo "[depot-start] Launching Depot server..."
cd "${BACKEND_DIR}"
exec "${PY}" run_server.py "${LAUNCHER_ARGS[@]}"
