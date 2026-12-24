<#
.SYNOPSIS
    Start Depot in development mode (FastAPI auto-reload + Vite dev server).
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root "backend\.venv\Scripts\python.exe"

. (Join-Path $PSScriptRoot "banner.ps1")
Show-DepotBanner -Mode "DEVELOPMENT"

if (-not (Test-Path $Py)) {
    throw "Backend virtualenv not found at $Py. Create it and run: pip install -r backend\requirements.txt"
}

Write-Host "Starting Depot backend on http://127.0.0.1:8000 ..." -ForegroundColor Yellow
$Backend = Start-Process -FilePath $Py -ArgumentList "-m", "uvicorn", "app.main:app", "--reload", "--host", "127.0.0.1", "--port", "8000" -WorkingDirectory (Join-Path $Root "backend") -PassThru

Write-Host "Starting Depot frontend Vite dev server on http://localhost:5173 ..." -ForegroundColor Cyan
Set-Location (Join-Path $Root "frontend")
try {
    npm run dev
} finally {
    if ($Backend -and -not $Backend.HasExited) {
        Stop-Process -Id $Backend.Id -Force
    }
}
