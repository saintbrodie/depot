#!/usr/bin/env bash
# Set up a native Linux or macOS (including Apple Silicon) development environment for Depot.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
FRONTEND_DIR="${ROOT_DIR}/frontend"
VENV_DIR="${BACKEND_DIR}/.venv"

echo "[depot-setup] Repository root: ${ROOT_DIR}"
echo "[depot-setup] Platform: $(uname -s) / $(uname -m)"

# Prefer Python 3.12, then 3.13/3.11/python3 (require >= 3.11 for enum.StrEnum)
PYTHON_BIN=""
for candidate in python3.12 python3.13 python3.11 python3; do
  if command -v "${candidate}" >/dev/null 2>&1; then
    if "${candidate}" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "${candidate}")"
      break
    fi
  fi
done
if [ -z "${PYTHON_BIN}" ]; then
  echo "[depot-setup] ERROR: Python 3.11+ is required but was not found on PATH." >&2
  exit 1
fi
echo "[depot-setup] Using Python: ${PYTHON_BIN} ($("${PYTHON_BIN}" --version))"

if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  echo "[depot-setup] ERROR: Node.js 20+ and npm are required but were not found on PATH." >&2
  exit 1
fi
echo "[depot-setup] Using Node: $(node --version), npm: $(npm --version)"

NEED_VENV=1
if [ -x "${VENV_DIR}/bin/python" ]; then
  EXISTING_VER="$("${VENV_DIR}/bin/python" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>/dev/null || echo "unknown")"
  if "${VENV_DIR}/bin/python" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
    NEED_VENV=0
    echo "[depot-setup] Reusing existing virtual environment (Python ${EXISTING_VER})."
  else
    echo "[depot-setup] Existing virtual environment uses Python '${EXISTING_VER}' (Depot requires 3.11+); recreating..."
    rm -rf "${VENV_DIR}"
  fi
fi
if [ "${NEED_VENV}" -eq 1 ]; then
  echo "[depot-setup] Creating virtual environment at ${VENV_DIR}..."
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
fi

echo "[depot-setup] Installing Python backend dependencies..."
"${VENV_DIR}/bin/python" -m pip install --upgrade pip
"${VENV_DIR}/bin/pip" install -r "${BACKEND_DIR}/requirements.txt"

echo "[depot-setup] Installing Node frontend dependencies..."
cd "${FRONTEND_DIR}"
if [ -f package-lock.json ]; then
  npm ci
else
  npm install
fi

# Probe optional media & archive tools (including macOS Apple Silicon Homebrew paths)
probe_tool() {
  local name="$1"
  shift
  if command -v "${name}" >/dev/null 2>&1; then
    echo "[depot-setup] Found ${name}: $(command -v "${name}")"
    return 0
  fi
  for p in "$@"; do
    if [ -x "${p}" ]; then
      echo "[depot-setup] Found ${name}: ${p}"
      return 0
    fi
  done
  echo "[depot-setup] Optional tool missing: ${name}"
  return 1
}

MISSING_TOOLS=0
probe_tool ffmpeg /opt/homebrew/bin/ffmpeg /usr/local/bin/ffmpeg /usr/bin/ffmpeg || MISSING_TOOLS=1
probe_tool ffprobe /opt/homebrew/bin/ffprobe /usr/local/bin/ffprobe /usr/bin/ffprobe || MISSING_TOOLS=1
probe_tool 7z /opt/homebrew/bin/7zz /opt/homebrew/bin/7z /usr/local/bin/7zz /usr/local/bin/7z /usr/bin/7z /usr/bin/7za || \
  probe_tool 7zz /opt/homebrew/bin/7zz /usr/local/bin/7zz || MISSING_TOOLS=1

if [ "${MISSING_TOOLS}" -ne 0 ]; then
  if [ "$(uname -s)" = "Darwin" ]; then
    echo "[depot-setup] Tip (macOS / Apple Silicon): brew install ffmpeg sevenzip"
  else
    echo "[depot-setup] Tip (Debian/Ubuntu): sudo apt-get install -y ffmpeg p7zip-full"
  fi
fi

if [ ! -f "${ROOT_DIR}/.env" ] && [ -f "${ROOT_DIR}/.env.example" ]; then
  echo "[depot-setup] Tip: copy .env.example to .env and configure DEPOT_SECRET_KEY & DEPOT_ADMIN_PASSWORD."
fi

echo "[depot-setup] Setup complete. Next: ./scripts/init-db.sh && ./scripts/dev.sh"
