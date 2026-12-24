<#
.SYNOPSIS
    Shared Y2K keygen / demoscene NFO-style colored ANSI wordmark banner for Depot.
    Dot-source this file or run it directly to preview the banner.

.NOTES
    Environment toggles:
      NO_COLOR=1          Strip ANSI colors (keep box/block art)
      DEPOT_NO_BANNER=1   Suppress banner output completely
      DEPOT_ASCII_ONLY=1  Use pure 7-bit ASCII fallback instead of CP437 block art
#>
function Show-DepotBanner {
    param(
        [string]$Mode = "",
        [switch]$NoBanner
    )
    if ($NoBanner -or $env:DEPOT_NO_BANNER -eq "1") {
        return
    }

    try {
        [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    } catch {
        # Ignore when stdout does not support changing console encoding
    }

    $UseColor = ($env:NO_COLOR -ne "1") -and ([string]::IsNullOrEmpty($env:NO_COLOR))
    $esc = [char]27

    if ($env:DEPOT_ASCII_ONLY -eq "1") {
        if ($UseColor) {
            $o1  = "$esc[38;5;208m"; $o2 = "$esc[38;5;202m"; $o3 = "$esc[38;5;166m"
            $w   = "$esc[1;97m";     $s  = "$esc[38;5;244m"; $dim = "$esc[38;5;240m"; $rst = "$esc[0m"
        } else {
            $o1 = ""; $o2 = ""; $o3 = ""; $w = ""; $s = ""; $dim = ""; $rst = ""
        }
        Write-Host ""
        Write-Host "  ${o1}###########\${rst}      ${w}######${rst}${s}:${rst}                                    ${w}##${rst}${s}:${rst}"
        Write-Host "  ${o1}#############\${rst}    ${w}##${rst}${s}:::${rst}${w}##${rst}                                  ${w}######${rst}${s}:${rst}"
        Write-Host "  ${o1}###############\${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}   ${s}.${rst}${w}#####${rst}${s}:${rst}   ${w}######${rst}${s}:${rst}    ${s}.${rst}${w}####${rst}${s}:${rst}     ${w}##${rst}${s}:::${rst}"
        Write-Host "  ${o2}######/${rst}   ${o2}######${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}  ${w}##${rst}${s}::::${rst}${w}##${rst}  ${w}##${rst}${s}::::${rst}${w}##${rst}   ${w}##${rst}${s}::::${rst}${w}##${rst}    ${w}##${rst}${s}:${rst}"
        Write-Host "  ${o2}####/${rst}     ${o2}######${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}  ${w}########${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}   ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}    ${w}##${rst}${s}:${rst}"
        Write-Host "  ${o2}####${rst}      ${o2}######${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}  ${w}##${rst}${s}::::::${rst}  ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}   ${w}##${rst}${s}:${rst}  ${s}:${rst}${w}##${rst}    ${w}##${rst}${s}:${rst}"
        Write-Host "  ${o3}####${rst}      ${o3}#####/${rst}  ${w}######${rst}${s}/${rst}   ${s}``${rst}${w}######${rst}${s}:${rst}  ${w}######${rst}${s}/${rst}    ${s}``${rst}${w}####${rst}${s}:``${rst}     ${s}``${rst}${w}####${rst}"
        Write-Host "  ${o3}####${rst}      ${o3}####/${rst}                       ${w}##${rst}${s}:${rst}"
        Write-Host "  ${dim}--------------------------------------------------------------------${rst}"
        if ($Mode) {
            Write-Host "  ${dim}UNIVERSAL CREATIVE ASSET CATALOG  ::  READ-ONLY${rst}  ${o1}[$Mode]${rst}"
        } else {
            Write-Host "  ${dim}UNIVERSAL CREATIVE ASSET CATALOG  ::  STRICTLY READ-ONLY${rst}"
        }
        Write-Host ""
        return
    }

    if ($UseColor) {
        $fr  = "$esc[38;5;240m"    # gunmetal border
        $o0  = "$esc[38;5;214m"    # amber-gold top highlight
        $o1  = "$esc[38;5;208m"    # blazing orange
        $o2  = "$esc[38;5;202m"    # Depot signature orange
        $o3  = "$esc[38;5;166m"    # burnt orange
        $o4  = "$esc[38;5;130m"    # deep ember
        $o5  = "$esc[38;5;94m"     # base fade shadow
        $c1  = "$esc[1;97m"        # chrome top (pure white)
        $c2  = "$esc[38;5;255m"    # chrome mid (silver)
        $c3  = "$esc[38;5;250m"    # chrome low (pewter)
        $bv1 = "$esc[38;5;75m"     # Y2K electric ice-blue bevel
        $bv2 = "$esc[38;5;67m"     # deep steel-blue bevel
        $sh  = "$esc[38;5;238m"    # drop shadow
        $cy  = "$esc[1;38;5;81m"   # keygen cyan accent
        $mg  = "$esc[38;5;208m"    # orange mode accent
        $txt = "$esc[38;5;252m"    # crisp subtitle text
        $rst = "$esc[0m"
    } else {
        $fr = ""; $o0 = ""; $o1 = ""; $o2 = ""; $o3 = ""; $o4 = ""; $o5 = ""
        $c1 = ""; $c2 = ""; $c3 = ""; $bv1 = ""; $bv2 = ""; $sh = ""
        $cy = ""; $mg = ""; $txt = ""; $rst = ""
    }

    $borderMid = ([string][char]0x2550) * 64
    $leftPillText = "/// DEPOT v0.1.0"
    $rightPillText = if ($Mode) { "MODE: $Mode" } else { "READ-ONLY :: READY" }
    $leftPillLen = $leftPillText.Length + 4   # "[ " + text + " ]"
    $rightPillLen = $rightPillText.Length + 4 # "[ " + text + " ]"
    $padLen = [Math]::Max(1, 74 - 6 - $leftPillLen - $rightPillLen)
    $botPad = ([string][char]0x2550) * $padLen

    Write-Host ""
    Write-Host "  ${fr}╔═${rst}${o4}░${rst}${o3}▒${rst}${o2}▓${rst}${o1}█${rst}${fr}${borderMid}${rst}${o1}█${rst}${o2}▓${rst}${o3}▒${rst}${o4}░${rst}${fr}═╗${rst}"
    Write-Host "  ${fr}║${rst}                                                                          ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o0}███████████▄${rst}      ${c1}███████▄${rst}                                      ${c1}██${rst}${bv1}▓${rst}     ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o1}█████████████▄${rst}    ${c1}██${rst}${bv1}▓${rst}${sh}░░░${rst}${c1}██${rst}${bv1}▓${rst}                                   ${c1}██████${rst}${bv1}▓${rst}   ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o1}███████████████${rst}   ${c1}██${rst}${bv1}▓${rst}   ${c1}██${rst}${bv1}▓${rst}   ${c1}▄█████▄${rst}    ${c1}███████▄${rst}    ${c1}▄█████▄${rst}    ${c1}██${rst}${bv1}▓${rst}     ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o2}███████▀${rst}  ${o2}█████${rst}   ${c2}██${rst}${bv1}▓${rst}   ${c2}██${rst}${bv1}▓${rst}   ${c2}██${rst}${bv1}▓${rst}${sh}░░░${rst}${c2}██${rst}${bv1}▓${rst}  ${c2}██${rst}${bv1}▓${rst}${sh}░░░${rst}${c2}██${rst}${bv1}▓${rst}  ${c2}██${rst}${bv1}▓${rst}${sh}░░░${rst}${c2}██${rst}${bv1}▓${rst}   ${c2}██${rst}${bv1}▓${rst}     ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o2}████▀${rst}     ${o2}█████${rst}   ${c2}██${rst}${bv2}▓${rst}   ${c2}██${rst}${bv2}▓${rst}   ${c2}████████${rst}${bv2}▓${rst}  ${c2}██${rst}${bv2}▓${rst}   ${c2}██${rst}${bv2}▓${rst}  ${c2}██${rst}${bv2}▓${rst}   ${c2}██${rst}${bv2}▓${rst}   ${c2}██${rst}${bv2}▓${rst}     ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o3}████${rst}      ${o3}█████${rst}   ${c3}██${rst}${bv2}▓${rst}   ${c3}██${rst}${bv2}▓${rst}   ${c3}██${rst}${bv2}▓${rst}${sh}░░░░░░${rst}  ${c3}██${rst}${bv2}▓${rst}   ${c3}██${rst}${bv2}▓${rst}  ${c3}██${rst}${bv2}▓${rst}   ${c3}██${rst}${bv2}▓${rst}   ${c3}██${rst}${bv2}▓${rst}     ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o3}████${rst}      ${o3}████▀${rst}   ${c3}███████▀${rst}   ${c3}▀██████${rst}${bv2}▓${rst}   ${c3}███████▀${rst}    ${c3}▀█████▀${rst}     ${c3}▀███${rst}${bv2}▓${rst}   ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o4}████${rst}      ${o4}███▀${rst}    ${sh}░░░░░░░${rst}     ${sh}░░░░░░░${rst}   ${c3}██${rst}${bv2}▓${rst}          ${sh}░░░░░${rst}       ${sh}░░░░${rst}   ${fr}║${rst}"
    Write-Host "  ${fr}║${rst}  ${o5}▀▀▀▀${rst}      ${o5}▀▀▀${rst}                            ${bv2}▀▀▀${rst}                            ${fr}║${rst}"
    Write-Host "  ${fr}╠════${rst}${cy}[${rst} ${o1}·:${rst} ${txt}UNIVERSAL CREATIVE ASSET CATALOG  //  STRICTLY READ-ONLY${rst} ${o1}:·${rst} ${cy}]${rst}${fr}════╣${rst}"
    Write-Host "  ${fr}╚═══${rst}${cy}[${rst} ${c1}${leftPillText}${rst} ${cy}]${rst}${fr}${botPad}${rst}${cy}[${rst} ${mg}${rightPillText}${rst} ${cy}]${rst}${fr}═══╝${rst}"
    Write-Host ""
}

if ($MyInvocation.InvocationName -ne ".") {
    Show-DepotBanner -Mode "PREVIEW"
}
