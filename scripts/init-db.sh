#!/usr/bin/env bash
# Initialize or upgrade the Depot SQLite database via Alembic and seed defaults.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
PY="${BACKEND_DIR}/.venv/bin/python"

if [ ! -x "${PY}" ]; then
  echo "[depot-init-db] ERROR: Python venv not found at ${PY}. Run ./scripts/setup.sh first." >&2
  exit 1
fi

cd "${BACKEND_DIR}"
echo "[depot-init-db] Running Alembic migrations..."
"${PY}" -m alembic upgrade head

echo "[depot-init-db] Seeding default categories, settings, and admin user (if missing)..."
"${PY}" -c "from app.database import get_session_factory, get_engine; from app.services.seed import ensure_schema, seed_defaults; ensure_schema(get_engine()); db = get_session_factory()(); seed_defaults(db); db.close(); print('Database initialized and seeded.')"
