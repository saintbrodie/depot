<#
.SYNOPSIS
    Create a safe online backup of Depot's SQLite database and configuration (never touches source asset libraries).
#>
param(
    [string]$BackupDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "backups")
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root "backend\.venv\Scripts\python.exe"
$DbFile = Join-Path $Root "data\depot.db"

if (-not (Test-Path $DbFile)) {
    throw "Database file not found at $DbFile"
}

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$Dest = Join-Path $BackupDir "depot_$Stamp.db"

& $Py -c "import sqlite3; src = sqlite3.connect(r'$DbFile'); dst = sqlite3.connect(r'$Dest'); src.backup(dst); dst.close(); src.close(); print('Backup written to $Dest')"

$EnvFile = Join-Path $Root ".env"
if (Test-Path $EnvFile) {
    Copy-Item -LiteralPath $EnvFile -Destination (Join-Path $BackupDir "env_$Stamp.bak")
}
Write-Host "Backup complete: $Dest" -ForegroundColor Green
