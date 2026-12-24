#!/usr/bin/env bash
# Verify and restore a Depot SQLite backup safely (stop Depot before running!).
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <backup_file>" >&2
  exit 1
fi

BACKUP_FILE="$1"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${DEPOT_DATA_DIR:-${ROOT_DIR}/data}"
DB_FILE="${DATA_DIR}/depot.db"

PY="${ROOT_DIR}/backend/.venv/bin/python"
if [ ! -x "${PY}" ]; then
  PY="$(command -v python3 || command -v python)"
fi

if [ ! -f "${BACKUP_FILE}" ]; then
  echo "[depot-restore] ERROR: Backup file not found: ${BACKUP_FILE}" >&2
  exit 1
fi

echo "[depot-restore] Verifying backup integrity and foreign keys..."
"${PY}" - "${BACKUP_FILE}" <<'PYEOF'
import sqlite3
import sys

path = sys.argv[1]
conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
try:
    integrity = conn.execute("PRAGMA integrity_check").fetchall()
    if integrity != [("ok",)]:
        raise SystemExit(f"[depot-restore] ERROR: integrity_check failed: {integrity}")
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise SystemExit(f"[depot-restore] ERROR: foreign_key_check failed ({len(fk)} violations)")
finally:
    conn.close()
print("[depot-restore] Backup verified: integrity ok, 0 foreign key violations.")
PYEOF

mkdir -p "${DATA_DIR}"
if [ -f "${DB_FILE}" ]; then
  STAMP="$(date +%Y%m%d_%H%M%S)"
  SAFETY_COPY="${DB_FILE}.pre_restore_${STAMP}"
  cp "${DB_FILE}" "${SAFETY_COPY}"
  echo "[depot-restore] Saved existing database copy to ${SAFETY_COPY}"
fi

# Remove stale WAL/SHM sidecars before replacing the main DB file
rm -f "${DB_FILE}-wal" "${DB_FILE}-shm"
cp "${BACKUP_FILE}" "${DB_FILE}"
echo "[depot-restore] Restored ${BACKUP_FILE} -> ${DB_FILE}. Restart Depot to resume."
