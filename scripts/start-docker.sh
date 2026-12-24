#!/usr/bin/env bash
# Unified Docker launcher for Depot on a Linux Docker home server.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ROOT_DIR}/.env"
PROD_COMPOSE="${ROOT_DIR}/docker/docker-compose.yml"
DEV_COMPOSE="${ROOT_DIR}/docker/docker-compose.dev.yml"

DEV_MODE=0
DO_BUILD=0
DO_PULL=0
TAIL_LOGS=0
ACTION="start"
NO_BANNER=0

usage() {
  cat <<'EOF'
Usage: ./scripts/start-docker.sh [options]

Options:
  --dev         Use docker/docker-compose.dev.yml (hot reload, isolated dev data)
  --build       Rebuild container image before starting
  --pull        Pull latest configured image before starting
  --logs        Follow container logs after starting
  --restart     Restart running Depot container(s)
  --stop        Stop running Depot container(s)
  --status      Show container status and health
  --no-banner   Suppress the colored ASCII wordmark banner
  -h, --help    Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dev) DEV_MODE=1; shift ;;
    --build) DO_BUILD=1; shift ;;
    --pull) DO_PULL=1; shift ;;
    --logs) TAIL_LOGS=1; shift ;;
    --restart) ACTION="restart"; shift ;;
    --stop) ACTION="stop"; shift ;;
    --status) ACTION="status"; shift ;;
    --no-banner) NO_BANNER=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[depot-docker] Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

# shellcheck source=scripts/banner.sh
source "${ROOT_DIR}/scripts/banner.sh"
if [ "${NO_BANNER}" -eq 0 ]; then
  if [ "${DEV_MODE}" -eq 1 ]; then
    depot_print_banner "DOCKER :: DEVELOPMENT"
  else
    depot_print_banner "DOCKER HOME SERVER"
  fi
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "[depot-docker] ERROR: docker CLI not found." >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "[depot-docker] ERROR: docker compose plugin not found." >&2
  exit 1
fi

if [ "${DEV_MODE}" -eq 1 ]; then
  COMPOSE_ARGS=(-f "${DEV_COMPOSE}")
else
  if [ ! -f "${ENV_FILE}" ]; then
    echo "[depot-docker] ERROR: ${ENV_FILE} not found. Run ./scripts/install-docker.sh first." >&2
    exit 1
  fi
  COMPOSE_ARGS=(--env-file "${ENV_FILE}" -f "${PROD_COMPOSE}")
fi

case "${ACTION}" in
  stop)
    echo "[depot-docker] Stopping Depot containers..."
    docker compose "${COMPOSE_ARGS[@]}" down
    exit 0
    ;;
  status)
    docker compose "${COMPOSE_ARGS[@]}" ps
    exit 0
    ;;
  restart)
    echo "[depot-docker] Restarting Depot containers..."
    docker compose "${COMPOSE_ARGS[@]}" restart
    ;;
  start)
    if [ "${DEV_MODE}" -eq 1 ]; then
      echo "[depot-docker] Starting development Docker stack (API :8000, Vite :5173)..."
      exec docker compose "${COMPOSE_ARGS[@]}" up
    fi
    if [ "${DO_PULL}" -eq 1 ]; then
      docker compose "${COMPOSE_ARGS[@]}" pull
    fi
    UP_ARGS=(up -d)
    if [ "${DO_BUILD}" -eq 1 ]; then
      UP_ARGS+=(--build)
    fi
    echo "[depot-docker] Starting Depot production container..."
    docker compose "${COMPOSE_ARGS[@]}" "${UP_ARGS[@]}"
    ;;
esac

if [ "${DEV_MODE}" -eq 0 ]; then
  PORT="$(grep -E '^DEPOT_PORT=' "${ENV_FILE}" | tail -n 1 | cut -d'=' -f2- || true)"
  BIND_IP="$(grep -E '^DEPOT_BIND_IP=' "${ENV_FILE}" | tail -n 1 | cut -d'=' -f2- || true)"
  ASSET_DIR="$(grep -E '^DEPOT_ASSET_PRIMARY_PATH=' "${ENV_FILE}" | tail -n 1 | cut -d'=' -f2- || true)"
  PORT="${PORT:-8000}"
  BIND_IP="${BIND_IP:-127.0.0.1}"

  echo "[depot-docker] Waiting for health check on http://127.0.0.1:${PORT}/api/health ..."
  HEALTH_OK=0
  for _ in $(seq 1 30); do
    if command -v curl >/dev/null 2>&1; then
      if curl -sf "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
        HEALTH_OK=1
        break
      fi
    elif command -v python3 >/dev/null 2>&1; then
      if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/api/health', timeout=2).read()" >/dev/null 2>&1; then
        HEALTH_OK=1
        break
      fi
    fi
    sleep 1
  done

  if [ "${HEALTH_OK}" -eq 1 ]; then
    echo "  Status:        HEALTHY"
    echo "  URL:           http://${BIND_IP}:${PORT}"
    if [ -n "${ASSET_DIR}" ]; then
      echo "  Asset mount:   ${ASSET_DIR} -> /assets/primary:ro"
    fi
    echo "  Logs:          ./scripts/start-docker.sh --logs"
    echo "  Stop:          ./scripts/start-docker.sh --stop"
  else
    echo "[depot-docker] WARNING: Health endpoint did not respond within 30s." >&2
    docker compose "${COMPOSE_ARGS[@]}" logs --tail 40
    exit 1
  fi
fi

if [ "${TAIL_LOGS}" -eq 1 ]; then
  exec docker compose "${COMPOSE_ARGS[@]}" logs -f
fi
