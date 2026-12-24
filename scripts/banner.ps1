<#
.SYNOPSIS
    Shared retro colored ASCII wordmark banner for Depot PowerShell launchers.
    Dot-source this file or run it directly to preview the banner.
#>
function Show-DepotBanner {
    param(
        [string]$Mode = "",
        [switch]$NoBanner
    )
    if ($NoBanner -or $env:DEPOT_NO_BANNER -eq "1") {
        return
    }

    $UseColor = $true
    if ($env:NO_COLOR) {
        $UseColor = $false
    }

    $esc = [char]27
    if ($UseColor) {
        $o1  = "$esc[38;5;208m"  # bright burnt orange (top of hangar icon)
        $o2  = "$esc[38;5;202m"  # classic Depot orange (mid)
        $o3  = "$esc[38;5;166m"  # deep amber-orange (base shadow)
        $w   = "$esc[1;97m"      # bold crisp white (wordmark face)
        $s   = "$esc[38;5;244m"  # slate gray (retro bevel shadow)
        $dim = "$esc[38;5;240m"  # muted divider & tagline
        $rst = "$esc[0m"
    } else {
        $o1 = ""; $o2 = ""; $o3 = ""; $w = ""; $s = ""; $dim = ""; $rst = ""
    }

    $lines = @(
        "",
        "  ${o1}###########\${rst}      ${w}######${rst}${s}:${rst}                                    ${w}##${rst}${s}:${rst}",
        "  ${o1}#############\${rst}    ${w}##${rst}${s}:::${rst}${w}##${rst}                                  ${w}######${rst}${s}:${rst}",
        "  ${o1}###############\${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}   ${s}.${rst}${w}#####${rst}${s}:${rst}   ${w}######${rst}${s}:${rst}    ${s}.${rst}${w}####${rst}${s}:${rst}     ${w}##${rst}${s}:::${rst}",
        "  ${o2}######/${rst}   ${o2}######${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}  ${w}##${rst}${s}::::${rst}${w}##${rst}  ${w}##${rst}${s}::::${rst}${w}##${rst}   ${w}##${rst}${s}::::${rst}${w}##${rst}    ${w}##${rst}${s}:${rst}",
        "  ${o2}####/${rst}     ${o2}######${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}  ${w}########${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}   ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}    ${w}##${rst}${s}:${rst}",
        "  ${o2}####${rst}      ${o2}######${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}  ${w}##${rst}${s}::::::${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}   ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}    ${w}##${rst}${s}:${rst}",
        "  ${o3}####${rst}      ${o3}#####/${rst}  ${w}######${rst}${s}/${rst}   ${s}``${rst}${w}######${rst}${s}:${rst}  ${w}######${rst}${s}/${rst}    ${s}``${rst}${w}####${rst}${s}:``${rst}     ${s}``${rst}${w}####${rst}",
        "  ${o3}####${rst}      ${o3}####/${rst}                       ${w}##${rst}${s}:${rst}",
        "  ${dim}--------------------------------------------------------------------${rst}"
    )

    foreach ($line in $lines) {
        Write-Host $line
    }
    if ($Mode) {
        Write-Host "  ${dim}UNIVERSAL CREATIVE ASSET CATALOG  ::  READ-ONLY${rst}  ${o1}[$Mode]${rst}"
    } else {
        Write-Host "  ${dim}UNIVERSAL CREATIVE ASSET CATALOG  ::  STRICTLY READ-ONLY${rst}"
    }
    Write-Host ""
}

if ($MyInvocation.InvocationName -ne ".") {
    Show-DepotBanner -Mode "PREVIEW"
}
