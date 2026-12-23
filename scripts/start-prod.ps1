<#
.SYNOPSIS
    Start Depot in production mode (builds frontend if missing, runs Alembic migrations, serves API + SPA).
    Use -ExposeLan to bind 0.0.0.0 for LAN access on initial start.
#>
param(
    [string]$BindHost = "",
    [int]$Port = 8000,
    [switch]$ExposeLan,
    [switch]$RebuildFrontend
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"
$Py = Join-Path $Backend ".venv\Scripts\python.exe"

if (-not (Test-Path $Py)) {
    throw "Backend virtualenv not found at $Py"
}

if ($RebuildFrontend -or -not (Test-Path (Join-Path $Frontend "dist\index.html"))) {
    Write-Host "Building frontend bundle..." -ForegroundColor Cyan
    Push-Location $Frontend
    npm run build
    Pop-Location
}

Write-Host "Applying database migrations..." -ForegroundColor Cyan
Push-Location $Backend
& $Py -m alembic upgrade head

$LauncherArgs = @("run_server.py", "--port", "$Port")
if ($BindHost) {
    $LauncherArgs += @("--host", $BindHost)
    Write-Host "Starting Depot server on $BindHost`:$Port ..." -ForegroundColor Green
} elseif ($ExposeLan) {
    $LauncherArgs += "--expose-lan"
    Write-Host "Starting Depot server exposed to LAN (0.0.0.0:$Port) ..." -ForegroundColor Green
} else {
    Write-Host "Starting Depot server (using saved LAN setting, port $Port) ..." -ForegroundColor Green
}

& $Py @LauncherArgs
Pop-Location
