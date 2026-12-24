#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${DEPOT_DATA_DIR:-/data}"
HOST="${DEPOT_HOST:-0.0.0.0}"
PORT="${DEPOT_PORT:-8000}"
GRACEFUL_TIMEOUT="${DEPOT_GRACEFUL_TIMEOUT:-15}"

mkdir -p "${DATA_DIR}/thumbnails" "${DATA_DIR}/archive_cache" "${DATA_DIR}/logs"

if [ ! -w "${DATA_DIR}" ]; then
  echo "[depot-entrypoint] ERROR: DEPOT_DATA_DIR (${DATA_DIR}) is not writable by uid=$(id -u)." >&2
  exit 1
fi

cd /app/backend

echo "[depot-entrypoint] Applying database migrations..."
python -m alembic upgrade head

UVICORN_ARGS=(
  "app.main:app"
  "--host" "${HOST}"
  "--port" "${PORT}"
  "--timeout-graceful-shutdown" "${GRACEFUL_TIMEOUT}"
)

if [ "${DEPOT_PROXY_HEADERS:-false}" = "true" ]; then
  UVICORN_ARGS+=(
    "--proxy-headers"
    "--forwarded-allow-ips" "${DEPOT_FORWARDED_ALLOW_IPS:-127.0.0.1}"
  )
fi

echo "[depot-entrypoint] Starting Depot on ${HOST}:${PORT} (data=${DATA_DIR})..."
exec python -m uvicorn "${UVICORN_ARGS[@]}"
