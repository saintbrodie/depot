#!/usr/bin/env bash
# Idempotent installer for Depot on a Linux Docker home server.
# Keeps SQLite & caches on local Docker host storage, separate from read-only (:ro) asset mounts.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_EXAMPLE="${ROOT_DIR}/.env.example"
ENV_FILE="${ROOT_DIR}/.env"
COMPOSE_FILE="${ROOT_DIR}/docker/docker-compose.yml"

ASSET_DIR=""
DATA_VOLUME="depot-data"
BIND_IP="127.0.0.1"
PORT="8000"
ADMIN_USERNAME="admin"
ADMIN_PASSWORD=""
APPROVED_INFERENCE_HOSTS=""
IMAGE=""
DO_PULL=0
NO_START=0
RECONFIGURE=0
NON_INTERACTIVE=0

usage() {
  cat <<'EOF'
Usage: ./scripts/install-docker.sh [options]

Options:
  --asset-dir PATH                  Host asset library directory mounted read-only (:ro)
  --data-volume NAME_OR_PATH        Local Docker volume or host SSD path for /data (default: depot-data)
  --bind-ip IP                      Host interface binding (default: 127.0.0.1; use 0.0.0.0 for LAN)
  --port PORT                       HTTP port (default: 8000)
  --admin-username USER             Initial admin username (default: admin)
  --admin-password PW               Initial admin password (prompted or generated if omitted)
  --approved-inference-hosts HOSTS  Comma-separated remote LAN Ollama/LM Studio hostnames or IPs
  --image IMAGE                     Override DEPOT_IMAGE (e.g. ghcr.io/<owner>/<repo>:v1.0.0)
  --pull                            Pull prebuilt image instead of building locally
  --no-start                        Write .env and validate Compose without starting the container
  --reconfigure                     Back up existing .env and rewrite it with provided options
  --non-interactive                 Do not prompt; use defaults and auto-generate secrets if needed
  -h, --help                        Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --asset-dir) ASSET_DIR="$2"; shift 2 ;;
    --data-volume) DATA_VOLUME="$2"; shift 2 ;;
    --bind-ip) BIND_IP="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --admin-username) ADMIN_USERNAME="$2"; shift 2 ;;
    --admin-password) ADMIN_PASSWORD="$2"; shift 2 ;;
    --approved-inference-hosts) APPROVED_INFERENCE_HOSTS="$2"; shift 2 ;;
    --image) IMAGE="$2"; shift 2 ;;
    --pull) DO_PULL=1; shift ;;
    --no-start) NO_START=1; shift ;;
    --reconfigure) RECONFIGURE=1; shift ;;
    --non-interactive) NON_INTERACTIVE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[depot-docker-install] Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

case "${PORT}" in
  ''|*[!0-9]*) echo "[depot-docker-install] ERROR: --port must be a number (1-65535)." >&2; exit 1 ;;
esac
if [ "${PORT}" -lt 1 ] || [ "${PORT}" -gt 65535 ]; then
  echo "[depot-docker-install] ERROR: --port must be between 1 and 65535." >&2
  exit 1
fi

# 1. Verify Docker & Docker Compose
if ! command -v docker >/dev/null 2>&1; then
  echo "[depot-docker-install] ERROR: docker CLI not found. Install Docker Engine first." >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "[depot-docker-install] ERROR: docker compose plugin not found." >&2
  exit 1
fi
if [ "${NO_START}" -eq 0 ] && ! docker info >/dev/null 2>&1; then
  echo "[depot-docker-install] ERROR: Docker daemon is not running or inaccessible to this user." >&2
  exit 1
fi

# 2. Choose asset library mount (and protect SQLite from living inside the asset mount)
if [ -z "${ASSET_DIR}" ]; then
  if [ "${NON_INTERACTIVE}" -eq 0 ] && [ -t 0 ]; then
    printf "Path to read-only host asset library [/mnt/assets/primary]: "
    read -r INPUT_ASSET
    ASSET_DIR="${INPUT_ASSET:-/mnt/assets/primary}"
  else
    ASSET_DIR="/mnt/assets/primary"
  fi
fi

# Refuse a bind-mounted /data path that resides inside the read-only source asset directory
case "${DATA_VOLUME}" in
  /*)
    NORM_ASSET="${ASSET_DIR%/}"
    NORM_DATA="${DATA_VOLUME%/}"
    if [ -n "${NORM_ASSET}" ] && { [ "${NORM_DATA}" = "${NORM_ASSET}" ] || [ "${NORM_DATA#${NORM_ASSET}/}" != "${NORM_DATA}" ]; }; then
      echo "[depot-docker-install] ERROR: --data-volume (${DATA_VOLUME}) must NOT be inside --asset-dir (${ASSET_DIR}). Keep SQLite on local host SSD." >&2
      exit 1
    fi
    ;;
esac

if [ ! -d "${ASSET_DIR}" ]; then
  echo "[depot-docker-install] WARNING: Asset directory '${ASSET_DIR}' does not exist yet. Mount your NAS/library before scanning."
elif [ -z "$(ls -A "${ASSET_DIR}" 2>/dev/null || true)" ]; then
  echo "[depot-docker-install] WARNING: Asset directory '${ASSET_DIR}' is currently empty (check NAS mount). Depot's empty_mount_guard protects existing catalogs."
fi

# 3. Safe .env bootstrap (preserve existing .env unless --reconfigure)
GENERATED_ADMIN_PW=""
generate_secret() {
  local nbytes="$1"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c "import secrets; print(secrets.token_urlsafe(${nbytes}))"
  elif command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 "${nbytes}" | tr '+/' '-_' | tr -d '=\n'
  else
    echo "[depot-docker-install] ERROR: Neither python3 nor openssl found to generate secrets." >&2
    exit 1
  fi
}

if [ -f "${ENV_FILE}" ] && [ "${RECONFIGURE}" -eq 0 ]; then
  echo "[depot-docker-install] Existing .env found; preserving it unchanged (pass --reconfigure to rewrite with backup)."
elif [ ! -f "${ENV_EXAMPLE}" ]; then
  echo "[depot-docker-install] ERROR: .env.example not found at ${ENV_EXAMPLE}" >&2
  exit 1
else
  if [ -f "${ENV_FILE}" ]; then
    STAMP="$(date +%Y%m%d_%H%M%S)"
    cp "${ENV_FILE}" "${ENV_FILE}.bak.${STAMP}"
    echo "[depot-docker-install] Backed up existing .env to ${ENV_FILE}.bak.${STAMP}"
  fi

  SECRET_KEY="$(generate_secret 48)"
  FINAL_ADMIN_PW="${ADMIN_PASSWORD}"
  if [ -z "${FINAL_ADMIN_PW}" ]; then
    if [ "${NON_INTERACTIVE}" -eq 0 ] && [ -t 0 ]; then
      printf "Set initial admin password for '%s' (leave blank to auto-generate): " "${ADMIN_USERNAME}"
      read -rs FINAL_ADMIN_PW
      echo ""
    fi
    if [ -z "${FINAL_ADMIN_PW}" ]; then
      FINAL_ADMIN_PW="$(generate_secret 18)"
      GENERATED_ADMIN_PW="${FINAL_ADMIN_PW}"
    fi
  fi

  if command -v python3 >/dev/null 2>&1; then
    DEPOT_INST_SECRET="${SECRET_KEY}" \
    DEPOT_INST_ADMIN_USER="${ADMIN_USERNAME}" \
    DEPOT_INST_ADMIN_PW="${FINAL_ADMIN_PW}" \
    DEPOT_INST_BIND_IP="${BIND_IP}" \
    DEPOT_INST_PORT="${PORT}" \
    DEPOT_INST_ASSET="${ASSET_DIR}" \
    DEPOT_INST_DATA_VOL="${DATA_VOLUME}" \
    DEPOT_INST_INFERENCE="${APPROVED_INFERENCE_HOSTS}" \
    DEPOT_INST_IMAGE="${IMAGE}" \
    python3 - "${ENV_EXAMPLE}" "${ENV_FILE}" <<'PYEOF'
import os, pathlib, sys
src_path, dst_path = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
updates = {
    "DEPOT_SECRET_KEY": os.environ["DEPOT_INST_SECRET"],
    "DEPOT_ADMIN_USERNAME": os.environ["DEPOT_INST_ADMIN_USER"],
    "DEPOT_ADMIN_PASSWORD": os.environ["DEPOT_INST_ADMIN_PW"],
    "DEPOT_BIND_IP": os.environ["DEPOT_INST_BIND_IP"],
    "DEPOT_PORT": os.environ["DEPOT_INST_PORT"],
    "DEPOT_ASSET_PRIMARY_PATH": os.environ["DEPOT_INST_ASSET"],
    "DEPOT_DATA_VOLUME": os.environ["DEPOT_INST_DATA_VOL"],
    "DEPOT_APPROVED_INFERENCE_HOSTS": os.environ["DEPOT_INST_INFERENCE"],
}
if os.environ.get("DEPOT_INST_IMAGE"):
    updates["DEPOT_IMAGE"] = os.environ["DEPOT_INST_IMAGE"]
seen = set()
out = []
for line in src_path.read_text(encoding="utf-8").splitlines():
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in line:
        key = line.split("=", 1)[0].strip()
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
            continue
    if stripped.startswith("#"):
        uncommented = stripped.lstrip("#").strip()
        if "=" in uncommented:
            key = uncommented.split("=", 1)[0].strip()
            if key in updates and key not in seen:
                out.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
    out.append(line)
for key, val in updates.items():
    if key not in seen:
        out.append(f"{key}={val}")
dst_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PYEOF
  else
    cp "${ENV_EXAMPLE}" "${ENV_FILE}"
    {
      echo ""
      echo "# Added by install-docker.sh"
      echo "DEPOT_SECRET_KEY=${SECRET_KEY}"
      echo "DEPOT_ADMIN_USERNAME=${ADMIN_USERNAME}"
      echo "DEPOT_ADMIN_PASSWORD=${FINAL_ADMIN_PW}"
      echo "DEPOT_BIND_IP=${BIND_IP}"
      echo "DEPOT_PORT=${PORT}"
      echo "DEPOT_ASSET_PRIMARY_PATH=${ASSET_DIR}"
      echo "DEPOT_DATA_VOLUME=${DATA_VOLUME}"
      echo "DEPOT_APPROVED_INFERENCE_HOSTS=${APPROVED_INFERENCE_HOSTS}"
      if [ -n "${IMAGE}" ]; then
        echo "DEPOT_IMAGE=${IMAGE}"
      fi
    } >> "${ENV_FILE}"
  fi
  chmod 600 "${ENV_FILE}"
  echo "[depot-docker-install] Wrote ${ENV_FILE} (mode 600)."
fi

# 4. Validate Docker Compose configuration
echo "[depot-docker-install] Validating Docker Compose configuration..."
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" config -q

if [ "${NO_START}" -eq 1 ]; then
  echo "[depot-docker-install] Validation complete (--no-start). Start with:"
  echo "  docker compose --env-file .env -f docker/docker-compose.yml up -d --build"
  exit 0
fi

# 5. Start container & wait for /api/health
if [ "${DO_PULL}" -eq 1 ]; then
  echo "[depot-docker-install] Pulling image and starting Depot..."
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" pull
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d
else
  echo "[depot-docker-install] Building image and starting Depot..."
  docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --build
fi

EFFECTIVE_PORT="$(grep -E '^DEPOT_PORT=' "${ENV_FILE}" | tail -n 1 | cut -d'=' -f2- || true)"
EFFECTIVE_PORT="${EFFECTIVE_PORT:-${PORT}}"

echo "[depot-docker-install] Waiting for health check on http://127.0.0.1:${EFFECTIVE_PORT}/api/health ..."
HEALTH_OK=0
for _ in $(seq 1 45); do
  if command -v curl >/dev/null 2>&1; then
    if curl -sf "http://127.0.0.1:${EFFECTIVE_PORT}/api/health" >/dev/null 2>&1; then
      HEALTH_OK=1
      break
    fi
  elif command -v python3 >/dev/null 2>&1; then
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${EFFECTIVE_PORT}/api/health', timeout=2).read()" >/dev/null 2>&1; then
      HEALTH_OK=1
      break
    fi
  fi
  sleep 1
done

if [ "${HEALTH_OK}" -ne 1 ]; then
  echo "[depot-docker-install] WARNING: Health endpoint did not respond within 45s. Inspect logs with:" >&2
  echo "  docker compose --env-file .env -f docker/docker-compose.yml logs --tail 80" >&2
  exit 1
fi

echo ""
echo "[depot-docker-install] Depot is running and healthy!"
echo "  URL:            http://${BIND_IP}:${EFFECTIVE_PORT}"
echo "  Admin username: ${ADMIN_USERNAME}"
if [ -n "${GENERATED_ADMIN_PW}" ]; then
  echo "  Generated admin password (save now): ${GENERATED_ADMIN_PW}"
fi
echo "  Data volume:    ${DATA_VOLUME} -> /data (local host storage)"
echo "  Asset mount:    ${ASSET_DIR} -> /assets/primary:ro (read-only)"
echo "  Logs:           docker compose --env-file .env -f docker/docker-compose.yml logs -f"
echo "  Backup DB:      docker exec depot python -c \"import sqlite3; s=sqlite3.connect('/data/depot.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d); d.close(); s.close()\""
