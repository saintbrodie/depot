#!/usr/bin/env bash
# Idempotent installer for Depot on native Linux and macOS (including Apple Silicon).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_EXAMPLE="${ROOT_DIR}/.env.example"
ENV_FILE="${ROOT_DIR}/.env"
FRONTEND_DIR="${ROOT_DIR}/frontend"
VENV_PY="${ROOT_DIR}/backend/.venv/bin/python"

BIND_HOST="127.0.0.1"
PORT="8000"
EXPOSE_LAN="false"
DATA_DIR="./data"
ADMIN_USERNAME="admin"
ADMIN_PASSWORD=""
SKIP_BUILD=0
INSTALL_DEPS=0
NON_INTERACTIVE=0

usage() {
  cat <<'EOF'
Usage: ./scripts/install.sh [options]

Options:
  --host HOST              Initial bind host (default: 127.0.0.1)
  --port PORT              Initial HTTP port (default: 8000)
  --expose-lan             Set DEPOT_EXPOSE_LAN=true (binds 0.0.0.0 on first boot)
  --data-dir DIR           Local app data directory (default: ./data)
  --admin-username USER    Initial admin username (default: admin)
  --admin-password PW      Initial admin password (prompted or generated if omitted)
  --skip-build             Skip frontend production build (npm run build)
  --install-deps           Install optional ffmpeg & 7-Zip via Homebrew / apt / dnf / pacman
  --non-interactive        Do not prompt; auto-generate a random admin password if omitted
  -h, --help               Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --host) BIND_HOST="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --expose-lan) EXPOSE_LAN="true"; shift ;;
    --data-dir) DATA_DIR="$2"; shift 2 ;;
    --admin-username) ADMIN_USERNAME="$2"; shift 2 ;;
    --admin-password) ADMIN_PASSWORD="$2"; shift 2 ;;
    --skip-build) SKIP_BUILD=1; shift ;;
    --install-deps) INSTALL_DEPS=1; shift ;;
    --non-interactive) NON_INTERACTIVE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[depot-install] Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

case "${PORT}" in
  ''|*[!0-9]*) echo "[depot-install] ERROR: --port must be a number (1-65535)." >&2; exit 1 ;;
esac
if [ "${PORT}" -lt 1 ] || [ "${PORT}" -gt 65535 ]; then
  echo "[depot-install] ERROR: --port must be between 1 and 65535." >&2
  exit 1
fi

OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"
echo "[depot-install] Platform: ${OS_NAME} / ${ARCH_NAME}"

# 1. Optionally install system media & archive dependencies
if [ "${INSTALL_DEPS}" -eq 1 ]; then
  if [ "${OS_NAME}" = "Darwin" ]; then
    if command -v brew >/dev/null 2>&1; then
      echo "[depot-install] Installing ffmpeg & sevenzip via Homebrew..."
      brew install ffmpeg sevenzip
    else
      echo "[depot-install] WARNING: Homebrew not found; install manually from https://brew.sh/" >&2
    fi
  elif [ "${OS_NAME}" = "Linux" ]; then
    SUDO=""
    if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
      SUDO="sudo"
    fi
    if command -v apt-get >/dev/null 2>&1; then
      echo "[depot-install] Installing ffmpeg & p7zip-full via apt-get..."
      ${SUDO} apt-get update && ${SUDO} apt-get install -y --no-install-recommends ffmpeg p7zip-full
    elif command -v dnf >/dev/null 2>&1; then
      echo "[depot-install] Installing ffmpeg & p7zip via dnf..."
      ${SUDO} dnf install -y ffmpeg p7zip p7zip-plugins || true
    elif command -v pacman >/dev/null 2>&1; then
      echo "[depot-install] Installing ffmpeg & 7zip via pacman..."
      ${SUDO} pacman -Sy --noconfirm ffmpeg 7zip
    else
      echo "[depot-install] WARNING: Unknown package manager; install ffmpeg and 7-Zip manually." >&2
    fi
  fi
fi

# 2. Set up Python venv, backend deps, frontend deps, and probe tools
"${ROOT_DIR}/scripts/setup.sh"

# 3. Build frontend production bundle unless skipped
if [ "${SKIP_BUILD}" -eq 0 ]; then
  echo "[depot-install] Building production frontend bundle..."
  (cd "${FRONTEND_DIR}" && npm run build)
else
  echo "[depot-install] Skipping frontend build (--skip-build)."
fi

# 4. Safe .env bootstrap (NEVER overwrite an existing .env)
GENERATED_ADMIN_PW=""
if [ -f "${ENV_FILE}" ]; then
  echo "[depot-install] Existing .env found; preserving it unchanged."
elif [ ! -f "${ENV_EXAMPLE}" ]; then
  echo "[depot-install] ERROR: .env.example not found at ${ENV_EXAMPLE}" >&2
  exit 1
else
  SECRET_KEY="$("${VENV_PY}" -c "import secrets; print(secrets.token_urlsafe(48))")"
  FINAL_ADMIN_PW="${ADMIN_PASSWORD}"
  if [ -z "${FINAL_ADMIN_PW}" ]; then
    if [ "${NON_INTERACTIVE}" -eq 0 ] && [ -t 0 ]; then
      printf "Set initial admin password for '%s' (leave blank to auto-generate): " "${ADMIN_USERNAME}"
      read -rs FINAL_ADMIN_PW
      echo ""
    fi
    if [ -z "${FINAL_ADMIN_PW}" ]; then
      FINAL_ADMIN_PW="$("${VENV_PY}" -c "import secrets; print(secrets.token_urlsafe(18))")"
      GENERATED_ADMIN_PW="${FINAL_ADMIN_PW}"
    fi
  fi

  DEPOT_INST_SECRET="${SECRET_KEY}" \
  DEPOT_INST_ADMIN_USER="${ADMIN_USERNAME}" \
  DEPOT_INST_ADMIN_PW="${FINAL_ADMIN_PW}" \
  DEPOT_INST_HOST="${BIND_HOST}" \
  DEPOT_INST_PORT="${PORT}" \
  DEPOT_INST_EXPOSE="${EXPOSE_LAN}" \
  DEPOT_INST_DATA="${DATA_DIR}" \
  "${VENV_PY}" - "${ENV_EXAMPLE}" "${ENV_FILE}" <<'PYEOF'
import os, pathlib, sys
src_path, dst_path = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
updates = {
    "DEPOT_SECRET_KEY": os.environ["DEPOT_INST_SECRET"],
    "DEPOT_ADMIN_USERNAME": os.environ["DEPOT_INST_ADMIN_USER"],
    "DEPOT_ADMIN_PASSWORD": os.environ["DEPOT_INST_ADMIN_PW"],
    "DEPOT_HOST": os.environ["DEPOT_INST_HOST"],
    "DEPOT_PORT": os.environ["DEPOT_INST_PORT"],
    "DEPOT_EXPOSE_LAN": os.environ["DEPOT_INST_EXPOSE"],
    "DEPOT_DATA_DIR": os.environ["DEPOT_INST_DATA"],
}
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
    out.append(line)
for key, val in updates.items():
    if key not in seen:
        out.append(f"{key}={val}")
dst_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PYEOF
  chmod 600 "${ENV_FILE}"
  echo "[depot-install] Wrote ${ENV_FILE} (mode 600) with a newly generated DEPOT_SECRET_KEY."
fi

# 5. Initialize database & seed defaults (idempotent)
"${ROOT_DIR}/scripts/init-db.sh"

echo ""
echo "[depot-install] Installation complete!"
echo "  Admin username: ${ADMIN_USERNAME}"
if [ -n "${GENERATED_ADMIN_PW}" ]; then
  echo "  Generated admin password (save now): ${GENERATED_ADMIN_PW}"
fi
echo "  Start production: ./scripts/start-prod.sh"
echo "  Start dev server: ./scripts/dev.sh"
echo "  Backup database:  ./scripts/backup.sh"
