#!/usr/bin/env bash
# Start Depot in native Linux/macOS production mode with automatic migrations and supervised bind reload.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
FRONTEND_DIR="${ROOT_DIR}/frontend"
PY="${BACKEND_DIR}/.venv/bin/python"

REBUILD_FRONTEND=0
LAUNCHER_ARGS=()

while [ "$#" -gt 0 ]; do
  case "$1" in
    --rebuild-frontend)
      REBUILD_FRONTEND=1
      shift
      ;;
    --expose-lan)
      LAUNCHER_ARGS+=("--expose-lan")
      shift
      ;;
    --host)
      LAUNCHER_ARGS+=("--host" "$2")
      shift 2
      ;;
    --port)
      LAUNCHER_ARGS+=("--port" "$2")
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--rebuild-frontend] [--expose-lan] [--host HOST] [--port PORT]"
      exit 0
      ;;
    *)
      echo "[depot-start] Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [ ! -x "${PY}" ]; then
  echo "[depot-start] ERROR: Python venv not found at ${PY}. Run ./scripts/setup.sh first." >&2
  exit 1
fi

# shellcheck source=scripts/banner.sh
source "${ROOT_DIR}/scripts/banner.sh"
depot_print_banner "PRODUCTION"

if [ "${REBUILD_FRONTEND}" -eq 1 ] || [ ! -d "${FRONTEND_DIR}/dist" ]; then
  echo "[depot-start] Building production frontend bundle..."
  (cd "${FRONTEND_DIR}" && npm run build)
fi

echo "[depot-start] Applying database migrations..."
(cd "${BACKEND_DIR}" && "${PY}" -m alembic upgrade head)

echo "[depot-start] Launching Depot server..."
cd "${BACKEND_DIR}"
exec "${PY}" run_server.py "${LAUNCHER_ARGS[@]}"
