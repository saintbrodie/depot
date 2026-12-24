<#
.SYNOPSIS
    Idempotent installer for Depot on Native Windows (PowerShell 5.1+ / 7+).

.DESCRIPTION
    Sets up backend\.venv, installs Python & Node dependencies, builds the React
    production bundle, bootstraps .env (never overwriting an existing .env),
    generates a strong DEPOT_SECRET_KEY, applies Alembic migrations, and seeds
    default categories, settings, and the initial admin user.

.EXAMPLE
    .\scripts\install.ps1
    .\scripts\install.ps1 -ExposeLan -Port 8000 -InstallOptionalTools
    .\scripts\install.ps1 -NonInteractive -SkipBuild
#>
[CmdletBinding()]
param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$ExposeLan,
    [string]$DataDir = "./data",
    [string]$AdminUsername = "admin",
    [string]$AdminPassword = "",
    [switch]$SkipBuild,
    [switch]$InstallOptionalTools,
    [switch]$NonInteractive,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Write-Host @"
Usage: .\scripts\install.ps1 [options]

Options:
  -BindHost <ip>           Initial bind host (default: 127.0.0.1)
  -Port <port>             Initial HTTP port (default: 8000)
  -ExposeLan               Set DEPOT_EXPOSE_LAN=true (binds 0.0.0.0 on first boot)
  -DataDir <path>          Local app data directory (default: ./data)
  -AdminUsername <name>    Initial admin username (default: admin)
  -AdminPassword <pass>    Initial admin password (prompted or generated if omitted)
  -SkipBuild               Skip frontend production build (npm run build)
  -InstallOptionalTools    Attempt to install missing ffmpeg / 7-Zip via winget
  -NonInteractive          Do not prompt; generate a random admin password if omitted
  -Help                    Show this help message
"@
    exit 0
}

$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"
$VenvDir = Join-Path $Backend ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$EnvExample = Join-Path $Root ".env.example"
$EnvFile = Join-Path $Root ".env"

if ($Port -lt 1 -or $Port -gt 65535) {
    throw "Port must be between 1 and 65535 (got $Port)."
}

Write-Host "[depot-install] Repository root: $Root" -ForegroundColor Cyan

# 1. Verify Python 3.11+ and resolve concrete python.exe (avoids PowerShell 5.1 array-splat quirks with `py -3`)
$PyExe = $null
if (Get-Command "py" -ErrorAction SilentlyContinue) {
    $ResolvedPy = (& py -3 -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null | Select-Object -Last 1)
    if ($LASTEXITCODE -eq 0 -and $ResolvedPy -and (Test-Path -LiteralPath $ResolvedPy.Trim())) {
        $PyExe = $ResolvedPy.Trim()
    }
}
if (-not $PyExe -and (Get-Command "python" -ErrorAction SilentlyContinue)) {
    $ResolvedPy = (& python -c "import sys; print(sys.executable if sys.version_info >= (3, 11) else '')" 2>$null | Select-Object -Last 1)
    if ($LASTEXITCODE -eq 0 -and $ResolvedPy -and (Test-Path -LiteralPath $ResolvedPy.Trim())) {
        $PyExe = $ResolvedPy.Trim()
    }
}
if (-not $PyExe) {
    throw "Python 3.11+ is required but was not found. Install from https://www.python.org/downloads/ (or: winget install Python.Python.3.12)"
}
$PyVer = & $PyExe --version
Write-Host "[depot-install] Using Python: $PyVer ($PyExe)" -ForegroundColor Green

# 2. Verify Node.js 20+ and npm
if (-not (Get-Command "node" -ErrorAction SilentlyContinue) -or -not (Get-Command "npm" -ErrorAction SilentlyContinue)) {
    throw "Node.js 20+ and npm are required. Install from https://nodejs.org/ (or: winget install OpenJS.NodeJS.LTS)"
}
$NodeVer = & node --version
$NpmVer = & npm --version
Write-Host "[depot-install] Using Node: $NodeVer, npm: $NpmVer" -ForegroundColor Green

# 3. Probe optional media & archive tools
function Find-DepotTool {
    param([string[]]$Names, [string[]]$ExtraPaths)
    foreach ($n in $Names) {
        $cmd = Get-Command $n -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    foreach ($p in $ExtraPaths) {
        if ($p -and (Test-Path -LiteralPath $p)) { return $p }
    }
    return $null
}

$FfmpegPath = Find-DepotTool -Names @("ffmpeg") -ExtraPaths @()
$FfprobePath = Find-DepotTool -Names @("ffprobe") -ExtraPaths @()
$SevenZipPath = Find-DepotTool -Names @("7z", "7za") -ExtraPaths @(
    "C:\Program Files\7-Zip\7z.exe",
    "C:\Program Files (x86)\7-Zip\7z.exe",
    (Join-Path $HOME "scoop\shims\7z.exe")
)

$HasWinget = [bool](Get-Command "winget" -ErrorAction SilentlyContinue)
if (-not $FfmpegPath -or -not $FfprobePath) {
    if ($InstallOptionalTools -and $HasWinget) {
        Write-Host "[depot-install] Installing FFmpeg via winget..." -ForegroundColor Cyan
        & winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[depot-install] WARNING: winget FFmpeg install returned exit code $LASTEXITCODE." -ForegroundColor Yellow
        }
    } else {
        Write-Host "[depot-install] Optional tool missing: ffmpeg/ffprobe (install with: winget install Gyan.FFmpeg)" -ForegroundColor Yellow
    }
} else {
    Write-Host "[depot-install] Found ffmpeg: $FfmpegPath" -ForegroundColor Green
}

if (-not $SevenZipPath) {
    if ($InstallOptionalTools -and $HasWinget) {
        Write-Host "[depot-install] Installing 7-Zip via winget..." -ForegroundColor Cyan
        & winget install --id 7zip.7zip -e --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[depot-install] WARNING: winget 7-Zip install returned exit code $LASTEXITCODE." -ForegroundColor Yellow
        }
    } else {
        Write-Host "[depot-install] Optional tool missing: 7-Zip (install with: winget install 7zip.7zip)" -ForegroundColor Yellow
    }
} else {
    Write-Host "[depot-install] Found 7-Zip: $SevenZipPath" -ForegroundColor Green
}

# 4. Create backend virtualenv & install Python dependencies (auto-rebuild if existing venv is < 3.11)
$NeedVenv = $true
if (Test-Path -LiteralPath $VenvPy) {
    $ExistingVer = (& $VenvPy -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null | Select-Object -Last 1)
    & $VenvPy -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $NeedVenv = $false
        Write-Host "[depot-install] Reusing existing virtual environment (Python $ExistingVer)." -ForegroundColor Green
    } else {
        Write-Host "[depot-install] Existing virtual environment uses Python '$ExistingVer' (Depot requires 3.11+); recreating with $PyVer..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force -LiteralPath $VenvDir
    }
}
if ($NeedVenv) {
    Write-Host "[depot-install] Creating Python virtual environment at $VenvDir..." -ForegroundColor Cyan
    & $PyExe -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create Python virtual environment." }
}

Write-Host "[depot-install] Installing backend Python dependencies..." -ForegroundColor Cyan
& $VenvPy -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed." }
& $VenvPy -m pip install -r (Join-Path $Backend "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Backend dependency installation failed." }

# 5. Install frontend dependencies & optionally build production bundle
Write-Host "[depot-install] Installing frontend Node dependencies..." -ForegroundColor Cyan
Push-Location $Frontend
try {
    if (Test-Path -LiteralPath "package-lock.json") {
        & npm ci
    } else {
        & npm install
    }
    if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }

    if (-not $SkipBuild) {
        Write-Host "[depot-install] Building production frontend bundle..." -ForegroundColor Cyan
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
    } else {
        Write-Host "[depot-install] Skipping frontend build (-SkipBuild)." -ForegroundColor Yellow
    }
} finally {
    Pop-Location
}

# 6. Safe .env bootstrap (NEVER overwrite an existing .env)
$GeneratedAdminPassword = ""
if (Test-Path -LiteralPath $EnvFile) {
    Write-Host "[depot-install] Existing .env found; preserving it unchanged." -ForegroundColor Yellow
} elseif (-not (Test-Path -LiteralPath $EnvExample)) {
    throw ".env.example not found at $EnvExample"
} else {
    Write-Host "[depot-install] Creating .env from .env.example..." -ForegroundColor Cyan
    $SecretKey = (& $VenvPy -c "import secrets; print(secrets.token_urlsafe(48))").Trim()
    if (-not $SecretKey) { throw "Failed to generate DEPOT_SECRET_KEY." }

    $FinalAdminPass = $AdminPassword
    if (-not $FinalAdminPass) {
        if (-not $NonInteractive) {
            $SecureInput = Read-Host -Prompt "Set initial admin password for '$AdminUsername' (leave blank to auto-generate)" -AsSecureString
            $Bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureInput)
            try {
                $FinalAdminPass = [Runtime.InteropServices.Marshal]::PtrToStringAuto($Bstr)
            } finally {
                [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($Bstr)
            }
        }
        if (-not $FinalAdminPass) {
            $FinalAdminPass = (& $VenvPy -c "import secrets; print(secrets.token_urlsafe(18))").Trim()
            $GeneratedAdminPassword = $FinalAdminPass
        }
    }

    $ExposeVal = if ($ExposeLan) { "true" } else { "false" }
    $EnvJson = @{
        DEPOT_SECRET_KEY     = $SecretKey
        DEPOT_ADMIN_USERNAME = $AdminUsername
        DEPOT_ADMIN_PASSWORD = $FinalAdminPass
        DEPOT_HOST           = $BindHost
        DEPOT_PORT           = "$Port"
        DEPOT_EXPOSE_LAN     = $ExposeVal
        DEPOT_DATA_DIR       = $DataDir
    } | ConvertTo-Json -Compress

    $EnvJson | & $VenvPy -c @"
import json, pathlib, sys
updates = json.loads(sys.stdin.read())
src = pathlib.Path(sys.argv[1]).read_text(encoding='utf-8')
lines = src.splitlines()
seen = set()
out = []
for line in lines:
    stripped = line.strip()
    if stripped and not stripped.startswith('#') and '=' in line:
        key = line.split('=', 1)[0].strip()
        if key in updates:
            out.append(f'{key}={updates[key]}')
            seen.add(key)
            continue
    out.append(line)
for key, val in updates.items():
    if key not in seen:
        out.append(f'{key}={val}')
pathlib.Path(sys.argv[2]).write_text('\n'.join(out) + '\n', encoding='utf-8')
"@ $EnvExample $EnvFile
    if ($LASTEXITCODE -ne 0) { throw "Failed to write .env file." }
    Write-Host "[depot-install] Wrote $EnvFile with a newly generated DEPOT_SECRET_KEY." -ForegroundColor Green
}

# 7. Initialize database (Alembic upgrade head + idempotent seed)
Write-Host "[depot-install] Initializing database and applying migrations..." -ForegroundColor Cyan
Push-Location $Backend
try {
    & $VenvPy -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed." }
    & $VenvPy -c "from app.database import get_session_factory, get_engine; from app.services.seed import ensure_schema, seed_defaults; ensure_schema(get_engine()); db = get_session_factory()(); seed_defaults(db); db.close(); print('[depot-install] Database initialized and seeded.')"
    if ($LASTEXITCODE -ne 0) { throw "Database seed failed." }
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "[depot-install] Installation complete!" -ForegroundColor Green
Write-Host "  Admin username: $AdminUsername"
if ($GeneratedAdminPassword) {
    Write-Host "  Generated admin password (save now): $GeneratedAdminPassword" -ForegroundColor Yellow
}
Write-Host "  Start production: .\scripts\start-prod.ps1"
Write-Host "  Start dev server: .\scripts\dev.ps1"
if ($ExposeLan) {
    Write-Host "  LAN firewall:     .\scripts\allow-lan-firewall.ps1 (run as Administrator if LAN clients are blocked)"
}
