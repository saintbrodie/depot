<#
.SYNOPSIS
    Initialize the Depot SQLite database via Alembic and seed default categories, settings, admin, and Unreal library.
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Py = Join-Path $Backend ".venv\Scripts\python.exe"

Push-Location $Backend
& $Py -m alembic upgrade head
& $Py -c "from app.database import get_session_factory, get_engine; from app.services.seed import ensure_schema, seed_defaults; ensure_schema(get_engine()); db = get_session_factory()(); seed_defaults(db); db.close(); print('Database initialized and seeded.')"
Pop-Location
