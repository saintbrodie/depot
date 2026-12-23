<#
.SYNOPSIS
    Creates a Windows Defender Firewall inbound allow rule so LAN devices can reach Depot.
    Run this script in an elevated (Administrator) PowerShell prompt.
#>
param(
    [int]$Port = 8000
)
$ErrorActionPreference = "Stop"
$RuleName = "Depot Asset Library (TCP $Port)"

$Existing = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
if ($Existing) {
    Write-Host "Firewall rule '$RuleName' already exists. Updating port/profiles..." -ForegroundColor Cyan
    Remove-NetFirewallRule -DisplayName $RuleName
}

New-NetFirewallRule `
    -DisplayName $RuleName `
    -Direction Inbound `
    -Protocol TCP `
    -LocalPort $Port `
    -Action Allow `
    -Profile Private,Domain | Out-Null

Write-Host "Created inbound Windows Firewall rule: $RuleName (Private, Domain)" -ForegroundColor Green
