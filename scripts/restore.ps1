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

& $Py (Join-Path $Root 'backend/scripts/restore_catalog.py') $BackupFile $DbFile
if ($LASTEXITCODE -ne 0) {
    throw "Depot restore failed"
}
