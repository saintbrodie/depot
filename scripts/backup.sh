#!/usr/bin/env bash
# Create a verified, WAL-safe online SQLite backup using sqlite3.Connection.backup()
# (never copies raw database files or touches source assets).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${DEPOT_DATA_DIR:-${ROOT_DIR}/data}"
BACKUP_DIR="${1:-${ROOT_DIR}/backups}"
DB_FILE="${DATA_DIR}/depot.db"
if [ -n "${DEPOT_DATABASE_URL:-}" ] && [[ "${DEPOT_DATABASE_URL}" == sqlite:///* ]]; then
  DB_FILE="${DEPOT_DATABASE_URL#sqlite:///}"
fi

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

chk = sqlite3.connect(f"file:{dst_path}?mode=ro", uri=True)
try:
    ic = chk.execute("PRAGMA integrity_check").fetchall()
    if ic != [("ok",)]:
        raise SystemExit(f"[depot-backup] ERROR: integrity_check failed: {ic}")
    fk = chk.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise SystemExit(f"[depot-backup] ERROR: foreign_key_check failed ({len(fk)} violations)")
finally:
    chk.close()
print(f"[depot-backup] Verified consistent backup written to {dst_path}")
PYEOF

if [ -f "${ROOT_DIR}/.env" ]; then
  cp "${ROOT_DIR}/.env" "${BACKUP_DIR}/env_${STAMP}.bak"
  echo "[depot-backup] Saved .env copy to ${BACKUP_DIR}/env_${STAMP}.bak"
fi

echo "[depot-backup] Complete: ${DEST}"
