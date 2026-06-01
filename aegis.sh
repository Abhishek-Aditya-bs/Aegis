#!/usr/bin/env bash
# AEGIS — interactive launcher (charm/gum TUI). Pick an action and a cluster;
# it shells out to aegis-up.sh / aegis-down.sh / aegis-test.sh.
#
# Prefer the direct scripts in automation; this is the friendly front door.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=aegis-lib.sh
source "${SCRIPT_DIR}/aegis-lib.sh"

if ! command -v gum >/dev/null 2>&1; then
  aegis::err "gum is required for the TUI (brew install gum)."
  aegis::say "Or use the scripts directly: ./aegis-up.sh  ./aegis-down.sh  ./aegis-test.sh"
  exit 1
fi

action="$(gum choose --header 'AEGIS — choose an action' \
  'Bring up a stack' 'Tear down' 'Run tests' 'Show status' 'Quit')"

case "${action}" in
  'Bring up a stack')
    choice="$(gum choose --header 'Cluster type' \
      'locks — distributed locks + leases' \
      'kv — versioned config store')"
    cluster="${choice%% *}"
    args=( --cluster "${cluster}" )
    if gum confirm 'Include observability (Prometheus / Grafana / Redis + telemetry feed)?'; then :; else args+=( --no-observability ); fi
    if gum confirm 'Launch the operator dashboard?'; then :; else args+=( --no-dashboard ); fi
    exec "${SCRIPT_DIR}/aegis-up.sh" "${args[@]}"
    ;;
  'Tear down')
    cluster="$(gum choose --header 'Tear down which stack?' all locks kv)"
    if gum confirm 'Also remove volumes (wipe Raft state)?'; then
      exec "${SCRIPT_DIR}/aegis-down.sh" --cluster "${cluster}" --volumes
    else
      exec "${SCRIPT_DIR}/aegis-down.sh" --cluster "${cluster}"
    fi
    ;;
  'Run tests')
    # aegis-test.sh is itself interactive (suite selection, LLM y/n, scope, cost).
    exec "${SCRIPT_DIR}/aegis-test.sh"
    ;;
  'Show status')
    cluster="$(gum choose --header 'Status for which cluster?' locks kv)"
    aegis::status "${cluster}"
    ;;
  *) exit 0;;
esac
