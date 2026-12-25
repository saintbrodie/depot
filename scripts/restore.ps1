<#
.SYNOPSIS
    Verify and restore a Depot SQLite catalog backup into a stopped destination (never touches source libraries).
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$BackupFile,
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

if (-not (Test-Path $BackupFile)) {
    throw "Backup file not found: $BackupFile"
}

$TargetDir = Split-Path -Parent $DbFile
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

# Refuse restore while another Depot process holds the catalog lock, and verify backup integrity first.
$CheckScript = @'
import msvcrt, os, sqlite3, sys
backup_path, db_path = sys.argv[1], sys.argv[2]
lock_path = db_path + ".depot-lock"
with open(lock_path, "a+b") as lh:
    lh.seek(0)
    try:
        msvcrt.locking(lh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise SystemExit("Another Depot process holds the catalog lock. Stop Depot before restoring.")
    try:
        conn = sqlite3.connect(f"file:{backup_path}?mode=ro", uri=True)
        try:
            ic = conn.execute("PRAGMA integrity_check").fetchall()
            if ic != [("ok",)]:
                raise SystemExit(f"Backup integrity_check failed: {ic}")
            fk = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk:
                raise SystemExit(f"Backup foreign_key_check failed ({len(fk)} violations)")
        finally:
            conn.close()
    finally:
        lh.seek(0)
        msvcrt.locking(lh.fileno(), msvcrt.LK_UNLCK, 1)
print("Backup verified: integrity ok, 0 foreign key violations.")
'@

$CheckScript | & $Py - $BackupFile $DbFile
if ($LASTEXITCODE -ne 0) {
    throw "Pre-restore verification failed"
}

if (Test-Path $DbFile) {
    $SafetyCopy = "$DbFile.pre_restore_" + (Get-Date -Format "yyyyMMdd_HHmmss")
    Copy-Item -LiteralPath $DbFile -Destination $SafetyCopy
    Write-Host "Saved existing DB copy to $SafetyCopy" -ForegroundColor Yellow
}

# Remove stale WAL/SHM sidecars before replacing the main SQLite database file
foreach ($Sidecar in @("$DbFile-wal", "$DbFile-shm")) {
    if (Test-Path $Sidecar) {
        Remove-Item -LiteralPath $Sidecar -Force
    }
}

Copy-Item -LiteralPath $BackupFile -Destination $DbFile -Force
Write-Host "Restored $BackupFile -> $DbFile. Start Depot to resume." -ForegroundColor Green
