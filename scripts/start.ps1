<#
.SYNOPSIS
    Unified launcher for Depot on Native Windows (production or development mode).

.EXAMPLE
    .\scripts\start.ps1
    .\scripts\start.ps1 -ExposeLan -Port 8000 -Open
    .\scripts\start.ps1 -Dev -Open
    .\scripts\start.ps1 -RebuildFrontend -NoBanner
#>
[CmdletBinding()]
param(
    [switch]$Dev,
    [string]$BindHost = "",
    [int]$Port = 0,
    [switch]$ExposeLan,
    [switch]$RebuildFrontend,
    [switch]$Open,
    [switch]$NoBanner,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Write-Host @"
Usage: .\scripts\start.ps1 [options]

Options:
  -Dev                Start FastAPI (--reload) + Vite HMR dev server
  -BindHost <ip>      Explicit initial bind host override (production mode)
  -Port <port>        Explicit initial HTTP port override (production mode)
  -ExposeLan          Start bound to 0.0.0.0 for LAN access (production mode)
  -RebuildFrontend    Rebuild frontend\dist before starting (production mode)
  -Open               Open Depot in your default browser after launching
  -NoBanner           Suppress the colored ASCII wordmark banner
  -Help               Show this help message
"@
    exit 0
}

$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"
$Py = Join-Path $Backend ".venv\Scripts\python.exe"

. (Join-Path $PSScriptRoot "banner.ps1")
$ModeLabel = if ($Dev) { "DEVELOPMENT" } elseif ($ExposeLan) { "PRODUCTION :: LAN" } else { "PRODUCTION" }
Show-DepotBanner -Mode $ModeLabel -NoBanner:$NoBanner

if (-not (Test-Path -LiteralPath $Py)) {
    throw "Backend virtualenv not found at $Py. Run .\scripts\install.ps1 first."
}
& $Py -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
    $BadVer = (& $Py --version 2>&1 | Select-Object -Last 1)
    throw "Backend virtualenv uses $BadVer, but Depot requires Python 3.11+. Run .\scripts\install.ps1 to recreate it automatically."
}

if ($Dev) {
    $ApiPort = if ($Port -gt 0) { $Port } else { 8000 }
    $ApiHost = if ($BindHost) { $BindHost } else { "127.0.0.1" }
    Write-Host "  Backend API:   http://${ApiHost}:${ApiPort}" -ForegroundColor Yellow
    Write-Host "  Frontend UI:   http://localhost:5173" -ForegroundColor Cyan
    Write-Host ""
    $BackendProc = Start-Process -FilePath $Py -ArgumentList "-m", "uvicorn", "app.main:app", "--reload", "--host", $ApiHost, "--port", "$ApiPort" -WorkingDirectory $Backend -PassThru
    if ($Open) {
        Start-Process "http://localhost:5173" | Out-Null
    }
    Push-Location $Frontend
    try {
        npm run dev
    } finally {
        Pop-Location
        if ($BackendProc -and -not $BackendProc.HasExited) {
            Stop-Process -Id $BackendProc.Id -Force
        }
    }
    exit 0
}

if ($RebuildFrontend -or -not (Test-Path -LiteralPath (Join-Path $Frontend "dist\index.html"))) {
    Write-Host "[depot-start] Building production frontend bundle..." -ForegroundColor Cyan
    Push-Location $Frontend
    try {
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
    } finally {
        Pop-Location
    }
}

Write-Host "[depot-start] Applying database migrations..." -ForegroundColor Cyan
Push-Location $Backend
try {
    & $Py -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed." }

    $LauncherArgs = @("run_server.py")
    if ($Port -gt 0) {
        $LauncherArgs += @("--port", "$Port")
    }
    $PortLabel = if ($Port -gt 0) { "$Port" } else { "saved port (default 8000)" }
    if ($BindHost) {
        $LauncherArgs += @("--host", $BindHost)
        Write-Host "  Listening on:  http://${BindHost} ($PortLabel)" -ForegroundColor Green
        $OpenUrl = "http://${BindHost}:" + ($(if ($Port -gt 0) { $Port } else { 8000 }))
    } elseif ($ExposeLan) {
        $LauncherArgs += "--expose-lan"
        Write-Host "  Listening on:  http://0.0.0.0 ($PortLabel - LAN enabled)" -ForegroundColor Green
        $OpenUrl = "http://127.0.0.1:" + ($(if ($Port -gt 0) { $Port } else { 8000 }))
    } else {
        Write-Host "  Listening on:  saved LAN/port settings (default http://127.0.0.1:8000)" -ForegroundColor Green
        $OpenUrl = "http://127.0.0.1:" + ($(if ($Port -gt 0) { $Port } else { 8000 }))
    }
    Write-Host ""
    if ($Open) {
        Start-Process $OpenUrl | Out-Null
    }
    & $Py @LauncherArgs
} finally {
    Pop-Location
}
