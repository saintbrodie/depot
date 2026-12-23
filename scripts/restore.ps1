<#
.SYNOPSIS
    Restore a Depot SQLite database backup (stop Depot first!).
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$BackupFile
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$DbFile = Join-Path $Root "data\depot.db"

if (-not (Test-Path $BackupFile)) {
    throw "Backup file not found: $BackupFile"
}

New-Item -ItemType Directory -Force -Path (Join-Path $Root "data") | Out-Null
if (Test-Path $DbFile) {
    $SafetyCopy = "$DbFile.pre_restore_" + (Get-Date -Format "yyyyMMdd_HHmmss")
    Copy-Item -LiteralPath $DbFile -Destination $SafetyCopy
    Write-Host "Saved existing DB copy to $SafetyCopy" -ForegroundColor Yellow
}
Copy-Item -LiteralPath $BackupFile -Destination $DbFile -Force
Write-Host "Restored $BackupFile -> $DbFile. Restart Depot." -ForegroundColor Green
