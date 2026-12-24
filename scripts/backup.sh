#!/usr/bin/env bash
# Create a consistent online SQLite backup using sqlite3.Connection.backup()
# (safe with WAL mode; never copies raw database files or touches source assets).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${DEPOT_DATA_DIR:-${ROOT_DIR}/data}"
BACKUP_DIR="${1:-${ROOT_DIR}/backups}"
DB_FILE="${DATA_DIR}/depot.db"

PY="${ROOT_DIR}/backend/.venv/bin/python"
if [ ! -x "${PY}" ]; then
  PY="$(command -v python3 || command -v python)"
fi

if [ ! -f "${DB_FILE}" ]; then
  echo "[depot-backup] ERROR: Database file not found at ${DB_FILE}" >&2
  exit 1
fi

mkdir -p "${BACKUP_DIR}"
STAMP="$(date +%Y%m%d_%H%M%S)"
DEST="${BACKUP_DIR}/depot_${STAMP}.db"

"${PY}" - "${DB_FILE}" "${DEST}" <<'PYEOF'
import sqlite3
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path)
dst = sqlite3.connect(dst_path)
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
print(f"[depot-backup] Consistent backup written to {dst_path}")
PYEOF

if [ -f "${ROOT_DIR}/.env" ]; then
  cp "${ROOT_DIR}/.env" "${BACKUP_DIR}/env_${STAMP}.bak"
  echo "[depot-backup] Saved .env copy to ${BACKUP_DIR}/env_${STAMP}.bak"
fi

echo "[depot-backup] Complete: ${DEST}"
