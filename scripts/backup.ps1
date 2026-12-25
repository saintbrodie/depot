<#
.SYNOPSIS
    Create a verified, WAL-safe online backup of Depot's SQLite catalog (never touches source asset libraries).
#>
param(
    [string]$BackupDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "backups"),
    [string]$DataDir = $(if ($env:DEPOT_DATA_DIR) { $env:DEPOT_DATA_DIR } else { Join-Path (Split-Path -Parent $PSScriptRoot) "data" }),
    [string]$DbFile = ""
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    $Py = "python"
}

if (-not $DbFile) {
    if ($env:DEPOT_DATABASE_URL -and $env:DEPOT_DATABASE_URL.StartsWith("sqlite:///")) {
        $DbFile = $env:DEPOT_DATABASE_URL.Substring(10)
    } else {
        $DbFile = Join-Path $DataDir "depot.db"
    }
}

if (-not (Test-Path $DbFile)) {
    throw "Database file not found at $DbFile"
}

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$Dest = Join-Path $BackupDir "depot_$Stamp.db"

$PyScript = @'
import sqlite3, sys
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
        raise SystemExit(f"Backup integrity_check failed: {ic}")
    fk = chk.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        raise SystemExit(f"Backup foreign_key_check failed ({len(fk)} violations)")
finally:
    chk.close()
print(f"Verified online backup written to {dst_path}")
'@

$PyScript | & $Py - $DbFile $Dest
if ($LASTEXITCODE -ne 0) {
    throw "SQLite backup verification failed"
}

$EnvFile = Join-Path $Root ".env"
if (Test-Path $EnvFile) {
    Copy-Item -LiteralPath $EnvFile -Destination (Join-Path $BackupDir "env_$Stamp.bak")
}
Write-Host "Backup complete: $Dest" -ForegroundColor Green
