#!/usr/bin/env bash
# Shared retro colored ASCII wordmark banner for Depot shell launchers.
# Source this file or execute it directly to preview the banner.
set -euo pipefail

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

  local o1="" o2="" o3="" w="" s="" dim="" rst=""
  if [ "${use_color}" -eq 1 ]; then
    o1=$'\033[38;5;208m'   # bright burnt orange (top of hangar icon)
    o2=$'\033[38;5;202m'   # classic Depot orange (mid)
    o3=$'\033[38;5;166m'   # deep amber-orange (base shadow)
    w=$'\033[1;97m'        # bold crisp white (wordmark face)
    s=$'\033[38;5;244m'    # slate gray (retro bevel shadow)
    dim=$'\033[38;5;240m'  # muted divider & tagline
    rst=$'\033[0m'
  fi

  printf '\n'
  printf '  %s###########\\%s      %s######%s%s:%s                                    %s##%s%s:%s\n'                                                                   "$o1" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst"
  printf '  %s#############\\%s    %s##%s%s:::%s%s##%s                                  %s######%s%s:%s\n'                                                          "$o1" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
  printf '  %s###############\\%s  %s##%s%s:%s  %s:%s%s##%s   %s.%s%s#####%s%s:%s   %s######%s%s:%s    %s.%s%s####%s%s:%s     %s##%s%s:::%s\n'                   "$o1" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst"
  printf '  %s######/%s   %s######%s  %s##%s%s:%s  %s:%s%s##%s  %s##%s%s::::%s%s##%s  %s##%s%s::::%s%s##%s   %s##%s%s::::%s%s##%s    %s##%s%s:%s\n'            "$o2" "$rst" "$o2" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
  printf '  %s####/%s     %s######%s  %s##%s%s:%s  %s:%s%s##%s  %s########%s  %s##%s%s:%s  %s:%s%s##%s   %s##%s%s:%s  %s:%s%s##%s    %s##%s%s:%s\n'            "$o2" "$rst" "$o2" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
  printf '  %s####%s      %s######%s  %s##%s%s:%s  %s:%s%s##%s  %s##%s%s::::::%s  %s##%s%s:%s  %s:%s%s##%s   %s##%s%s:%s  %s:%s%s##%s    %s##%s%s:%s\n'            "$o2" "$rst" "$o2" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$w" "$rst" "$s" "$rst"
  printf '  %s####%s      %s#####/%s  %s######%s%s/%s   %s`%s%s######%s%s:%s  %s######%s%s/%s    %s`%s%s####%s%s:`%s     %s`%s%s####%s\n'                        "$o3" "$rst" "$o3" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst" "$s" "$rst" "$s" "$rst" "$w" "$rst"
  printf '  %s####%s      %s####/%s                       %s##%s%s:%s\n'                                                                                           "$o3" "$rst" "$o3" "$rst" "$w" "$rst" "$s" "$rst"
  printf '  %s--------------------------------------------------------------------%s\n' "$dim" "$rst"
  if [ -n "${mode}" ]; then
    printf '  %sUNIVERSAL CREATIVE ASSET CATALOG  ::  READ-ONLY%s  %s[%s]%s\n' "$dim" "$rst" "$o1" "$mode" "$rst"
  else
    printf '  %sUNIVERSAL CREATIVE ASSET CATALOG  ::  STRICTLY READ-ONLY%s\n' "$dim" "$rst"
  fi
  printf '\n'
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  DEPOT_FORCE_COLOR="${DEPOT_FORCE_COLOR:-0}" depot_print_banner "${1:-PREVIEW}"
fi
