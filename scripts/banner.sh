#!/usr/bin/env bash
# Shared Y2K keygen / demoscene NFO-style colored ANSI wordmark banner for Depot.
# Source this file or execute it directly to preview the banner.
#
# Environment toggles:
#   NO_COLOR=1          Strip ANSI colors (keep box/block art)
#   DEPOT_NO_BANNER=1   Suppress banner output completely
#   DEPOT_ASCII_ONLY=1  Use pure 7-bit ASCII fallback instead of CP437 block art
#   DEPOT_FORCE_COLOR=1 Force ANSI color output even when stdout is not a TTY
set -euo pipefail

_depot_repeat() {
  local ch="$1" count="$2" out="" i=0
  while [ "$i" -lt "$count" ]; do
    out="${out}${ch}"
    i=$((i + 1))
  done
  printf '%s' "$out"
}

depot_print_banner() {
  local mode="${1:-}"
  if [ "${DEPOT_NO_BANNER:-0}" = "1" ]; then
    return 0
  fi

  local use_color=0
  if [ "${DEPOT_FORCE_COLOR:-0}" = "1" ]; then
    use_color=1
  elif [ -z "${NO_COLOR:-}" ] && [ -t 1 ]; then
    use_color=1
  fi

  if [ "${DEPOT_ASCII_ONLY:-0}" = "1" ]; then
    local o1="" o2="" o3="" w="" s="" dim="" rst=""
    if [ "${use_color}" -eq 1 ]; then
      o1=$'\033[38;5;208m'
      o2=$'\033[38;5;202m'
      o3=$'\033[38;5;166m'
      w=$'\033[1;97m'
      s=$'\033[38;5;244m'
      dim=$'\033[38;5;240m'
      rst=$'\033[0m'
    fi
    printf '\n'
    printf '  %s###########\\%s      %s######%s%s:%s                                    %s##%s%s:%s\n' "$o1" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst"
    printf '  %s#############\\%s    %s##%s%s:::%s%s##%s                                  %s######%s%s:%s\n' "$o1" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
    printf '  %s###############\\%s  %s##%s%s:%s  %s:%s%s##%s   %s.%s%s#####%s%s:%s   %s######%s%s:%s    %s.%s%s####%s%s:%s     %s##%s%s:::%s\n' "$o1" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst"
    printf '  %s######/%s   %s######%s  %s##%s%s:%s  %s:%s%s##%s  %s##%s%s::::%s%s##%s  %s##%s%s::::%s%s##%s   %s##%s%s::::%s%s##%s    %s##%s%s:%s\n' "$o2" "$rst" "$o2" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
    printf '  %s####/%s     %s######%s  %s##%s%s:%s  %s:%s%s##%s  %s########%s  %s##%s%s:%s  %s:%s%s##%s   %s##%s%s:%s  %s:%s%s##%s    %s##%s%s:%s\n' "$o2" "$rst" "$o2" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
    printf '  %s####%s      %s######%s  %s##%s%s:%s  %s:%s%s##%s  %s##%s%s::::::%s  %s##%s%s:%s  %s:%s%s##%s   %s##%s%s:%s  %s:%s%s##%s    %s##%s%s:%s\n' "$o2" "$rst" "$o2" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
    printf '  %s####%s      %s#####/%s  %s######%s%s/%s   %s`%s%s######%s%s:%s  %s######%s%s/%s    %s`%s%s####%s%s:`%s     %s`%s%s####%s\n' "$o3" "$rst" "$o3" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst"
    printf '  %s####%s      %s####/%s                       %s##%s%s:%s\n' "$o3" "$rst" "$o3" "$rst" "$w" "$rst" "$s" "$rst"
    printf '  %s--------------------------------------------------------------------%s\n' "$dim" "$rst"
    if [ -n "${mode}" ]; then
      printf '  %sUNIVERSAL CREATIVE ASSET CATALOG  ::  READ-ONLY%s  %s[%s]%s\n' "$dim" "$rst" "$o1" "$mode" "$rst"
    else
      printf '  %sUNIVERSAL CREATIVE ASSET CATALOG  ::  STRICTLY READ-ONLY%s\n' "$dim" "$rst"
    fi
    printf '\n'
    return 0
  fi

  local fr="" o0="" o1="" o2="" o3="" o4="" o5=""
  local c1="" c2="" c3="" bv1="" bv2="" sh="" cy="" mg="" txt="" rst=""
  if [ "${use_color}" -eq 1 ]; then
    fr=$'\033[38;5;240m'    # gunmetal border
    o0=$'\033[38;5;214m'    # amber-gold top highlight
    o1=$'\033[38;5;208m'    # blazing orange
    o2=$'\033[38;5;202m'    # Depot signature orange
    o3=$'\033[38;5;166m'    # burnt orange
    o4=$'\033[38;5;130m'    # deep ember
    o5=$'\033[38;5;94m'     # base fade shadow
    c1=$'\033[1;97m'        # chrome top (pure white)
    c2=$'\033[38;5;255m'    # chrome mid (silver)
    c3=$'\033[38;5;250m'    # chrome low (pewter)
    bv1=$'\033[38;5;75m'    # Y2K electric ice-blue bevel
    bv2=$'\033[38;5;67m'    # deep steel-blue bevel
    sh=$'\033[38;5;238m'    # drop shadow
    cy=$'\033[1;38;5;81m'   # keygen cyan accent
    mg=$'\033[38;5;208m'    # orange mode accent
    txt=$'\033[38;5;252m'   # crisp subtitle text
    rst=$'\033[0m'
  fi

  local border_mid
  border_mid="$(_depot_repeat '═' 64)"

  local right_pill
  if [ -n "${mode}" ]; then
    right_pill="[ MODE: ${mode} ]"
  else
    right_pill="[ READ-ONLY :: READY ]"
  fi
  local left_pill="[ /// DEPOT v0.1.0 ]"
  local inner_w=74
  local pad_len=$((inner_w - 6 - ${#left_pill} - ${#right_pill}))
  if [ "${pad_len}" -lt 1 ]; then
    pad_len=1
  fi
  local bot_pad
  bot_pad="$(_depot_repeat '═' "${pad_len}")"

  printf '\n'
  printf '  %s╔═%s%s░%s%s▒%s%s▓%s%s█%s%s%s%s%s█%s%s▓%s%s▒%s%s░%s%s═╗%s\n' \
    "$fr" "$rst" "$o4" "$rst" "$o3" "$rst" "$o2" "$rst" "$o1" "$rst" "$fr" "$border_mid" "$rst" "$o1" "$rst" "$o2" "$rst" "$o3" "$rst" "$o4" "$rst" "$fr" "$rst"
  printf '  %s║%s                                                                          %s║%s\n' "$fr" "$rst" "$fr" "$rst"

  # Row 1
  printf '  %s║%s  %s███████████▄%s      %s███████▄%s                                      %s██%s%s▓%s     %s║%s\n' \
    "$fr" "$rst" "$o0" "$rst" "$c1" "$rst" "$c1" "$rst" "$bv1" "$rst" "$fr" "$rst"
  # Row 2
  printf '  %s║%s  %s█████████████▄%s    %s██%s%s▓%s%s░░░%s%s██%s%s▓%s                                   %s██████%s%s▓%s   %s║%s\n' \
    "$fr" "$rst" "$o1" "$rst" "$c1" "$rst" "$bv1" "$rst" "$sh" "$rst" "$c1" "$rst" "$bv1" "$rst" "$c1" "$rst" "$bv1" "$rst" "$fr" "$rst"
  # Row 3
  printf '  %s║%s  %s███████████████%s   %s██%s%s▓%s   %s██%s%s▓%s   %s▄█████▄%s    %s███████▄%s    %s▄█████▄%s    %s██%s%s▓%s     %s║%s\n' \
    "$fr" "$rst" "$o1" "$rst" "$c1" "$rst" "$bv1" "$rst" "$c1" "$rst" "$bv1" "$rst" "$c1" "$rst" "$c1" "$rst" "$c1" "$rst" "$c1" "$rst" "$bv1" "$rst" "$fr" "$rst"
  # Row 4
  printf '  %s║%s  %s███████▀%s  %s█████%s   %s██%s%s▓%s   %s██%s%s▓%s   %s██%s%s▓%s%s░░░%s%s██%s%s▓%s  %s██%s%s▓%s%s░░░%s%s██%s%s▓%s  %s██%s%s▓%s%s░░░%s%s██%s%s▓%s   %s██%s%s▓%s     %s║%s\n' \
    "$fr" "$rst" "$o2" "$rst" "$o2" "$rst" "$c2" "$rst" "$bv1" "$rst" "$c2" "$rst" "$bv1" "$rst" "$c2" "$rst" "$bv1" "$rst" "$sh" "$rst" "$c2" "$rst" "$bv1" "$rst" "$c2" "$rst" "$bv1" "$rst" "$sh" "$rst" "$c2" "$rst" "$bv1" "$rst" "$c2" "$rst" "$bv1" "$rst" "$sh" "$rst" "$c2" "$rst" "$bv1" "$rst" "$c2" "$rst" "$bv1" "$rst" "$fr" "$rst"
  # Row 5
  printf '  %s║%s  %s████▀%s     %s█████%s   %s██%s%s▓%s   %s██%s%s▓%s   %s████████%s%s▓%s  %s██%s%s▓%s   %s██%s%s▓%s  %s██%s%s▓%s   %s██%s%s▓%s   %s██%s%s▓%s     %s║%s\n' \
    "$fr" "$rst" "$o2" "$rst" "$o2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$c2" "$rst" "$bv2" "$rst" "$fr" "$rst"
  # Row 6
  printf '  %s║%s  %s████%s      %s█████%s   %s██%s%s▓%s   %s██%s%s▓%s   %s██%s%s▓%s%s░░░░░░%s  %s██%s%s▓%s   %s██%s%s▓%s  %s██%s%s▓%s   %s██%s%s▓%s   %s██%s%s▓%s     %s║%s\n' \
    "$fr" "$rst" "$o3" "$rst" "$o3" "$rst" "$c3" "$rst" "$bv2" "$rst" "$c3" "$rst" "$bv2" "$rst" "$c3" "$rst" "$bv2" "$rst" "$sh" "$rst" "$c3" "$rst" "$bv2" "$rst" "$c3" "$rst" "$bv2" "$rst" "$c3" "$rst" "$bv2" "$rst" "$c3" "$rst" "$bv2" "$rst" "$c3" "$rst" "$bv2" "$rst" "$fr" "$rst"
  # Row 7
  printf '  %s║%s  %s████%s      %s████▀%s   %s███████▀%s   %s▀██████%s%s▓%s   %s███████▀%s    %s▀█████▀%s     %s▀███%s%s▓%s   %s║%s\n' \
    "$fr" "$rst" "$o3" "$rst" "$o3" "$rst" "$c3" "$rst" "$c3" "$rst" "$bv2" "$rst" "$c3" "$rst" "$c3" "$rst" "$c3" "$rst" "$bv2" "$rst" "$fr" "$rst"
  # Row 8
  printf '  %s║%s  %s████%s      %s███▀%s    %s░░░░░░░%s     %s░░░░░░░%s   %s██%s%s▓%s          %s░░░░░%s       %s░░░░%s   %s║%s\n' \
    "$fr" "$rst" "$o4" "$rst" "$o4" "$rst" "$sh" "$rst" "$sh" "$rst" "$c3" "$rst" "$bv2" "$rst" "$sh" "$rst" "$sh" "$rst" "$fr" "$rst"
  # Row 9
  printf '  %s║%s  %s▀▀▀▀%s      %s▀▀▀%s                            %s▀▀▀%s                            %s║%s\n' \
    "$fr" "$rst" "$o5" "$rst" "$o5" "$rst" "$bv2" "$rst" "$fr" "$rst"

  printf '  %s╠════%s%s[%s %s·:%s %sUNIVERSAL CREATIVE ASSET CATALOG  //  STRICTLY READ-ONLY%s %s:·%s %s]%s%s════╣%s\n' \
    "$fr" "$rst" "$cy" "$rst" "$o1" "$rst" "$txt" "$rst" "$o1" "$rst" "$cy" "$rst" "$fr" "$rst"
  printf '  %s╚═══%s%s[%s %s/// DEPOT v0.1.0%s %s]%s%s%s%s%s[%s %s%s%s %s]%s%s═══╝%s\n' \
    "$fr" "$rst" "$cy" "$rst" "$c1" "$rst" "$cy" "$rst" \
    "$fr" "$bot_pad" "$rst" \
    "$cy" "$rst" "$mg" "${right_pill:2:${#right_pill}-4}" "$rst" "$cy" "$rst" \
    "$fr" "$rst"
  printf '\n'
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  DEPOT_FORCE_COLOR="${DEPOT_FORCE_COLOR:-0}" depot_print_banner "${1:-PREVIEW}"
fi
