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

mkdir -p "$(dirname "${DB_FILE}")"

echo "[depot-restore] Checking catalog lock and verifying backup integrity..."
"${PY}" - "${BACKUP_FILE}" "${DB_FILE}" <<'PYEOF'
import fcntl
import sqlite3
import sys

backup_path, db_path = sys.argv[1], sys.argv[2]
lock_path = db_path + ".depot-lock"
with open(lock_path, "a+b") as lh:
    try:
        fcntl.flock(lh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("[depot-restore] ERROR: Another Depot process holds the catalog lock. Stop Depot first.")
    try:
        conn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchall()
            if integrity != [("ok",)]:
                raise SystemExit(f"[depot-restore] ERROR: integrity_check failed: {integrity}")
            fk = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk:
                raise SystemExit(f"[depot-restore] ERROR: foreign_key_check failed ({len(fk)} violations)")
        finally:
            conn.close()
    finally:
        fcntl.flock(lh.fileno(), fcntl.LOCK_UN)
print("[depot-restore] Backup verified: integrity ok, 0 foreign key violations.")
PYEOF

if [ -f "${DB_FILE}" ]; then
  STAMP="$(date +%Y%m%d_%H%M%S)"
  SAFETY_COPY="${DB_FILE}.pre_restore_${STAMP}"
  cp "${DB_FILE}" "${SAFETY_COPY}"
  echo "[depot-restore] Saved existing database copy to ${SAFETY_COPY}"
fi

# Remove stale WAL/SHM sidecars before replacing the main DB file
rm -f "${DB_FILE}-wal" "${DB_FILE}-shm"
cp "${BACKUP_FILE}" "${DB_FILE}"
echo "[depot-restore] Restored ${BACKUP_FILE} -> ${DB_FILE}. Start Depot to resume."
