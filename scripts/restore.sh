#!/usr/bin/env bash
# Verify and restore a Depot SQLite backup safely into a stopped destination (stop Depot first!).
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <backup_file>" >&2
  exit 1
fi

BACKUP_FILE="$1"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${DEPOT_DATA_DIR:-${ROOT_DIR}/data}"
DB_FILE="${DATA_DIR}/depot.db"
if [ -n "${DEPOT_DATABASE_URL:-}" ] && [[ "${DEPOT_DATABASE_URL}" == sqlite:///* ]]; then
  DB_FILE="${DEPOT_DATABASE_URL#sqlite:///}"
fi

PY="${ROOT_DIR}/backend/.venv/bin/python"
if [ ! -x "${PY}" ]; then
  PY="$(command -v python3 || command -v python)"
fi

if [ ! -f "${BACKUP_FILE}" ]; then
  echo "[depot-restore] ERROR: Backup file not found: ${BACKUP_FILE}" >&2
  exit 1
fi

exec "${PY}" "${ROOT_DIR}/backend/scripts/restore_catalog.py" "${BACKUP_FILE}" "${DB_FILE}"
