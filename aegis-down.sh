#!/usr/bin/env bash
# Tear down AEGIS stacks and stop the dashboard.
#
#   ./aegis-down.sh                  # stop both lock + kv stacks
#   ./aegis-down.sh --cluster kv
#   ./aegis-down.sh --cluster all --volumes   # also wipe Raft logs/snapshots
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=aegis-lib.sh
source "${SCRIPT_DIR}/aegis-lib.sh"

CLUSTER=""; VOLUMES=0
usage() {
  cat <<EOF
Usage: ./aegis-down.sh [--cluster locks|kv|all] [--volumes]
  --cluster   which stack to stop (default: all)
  --volumes   also remove named volumes (wipes Raft state)
EOF
}
while [[ $# -gt 0 ]]; do
  case "$1" in
    --cluster) CLUSTER="${2:-}"; shift 2;;
    --volumes) VOLUMES=1; shift;;
    -h|--help) usage; exit 0;;
    *) aegis::err "unknown arg: $1"; usage; exit 2;;
  esac
done

aegis::header "AEGIS down — cluster=${CLUSTER:-all} volumes=${VOLUMES}"

# Stop the dashboard (host-side Node process).
if [[ -f "${AEGIS_RUN_DIR}/dashboard.pid" ]]; then
  pid="$(cat "${AEGIS_RUN_DIR}/dashboard.pid")"
  if kill "${pid}" 2>/dev/null; then aegis::ok "stopped dashboard (pid ${pid})"; fi
  rm -f "${AEGIS_RUN_DIR}/dashboard.pid"
fi

down_one() {
  aegis::cluster_config "$1"
  # Project-scoped down removes every container/network in the project, incl.
  # observability + telemetry-overlay services, regardless of -f files used.
  if [[ "${VOLUMES}" == "1" ]]; then
    docker compose -p "${PROJECT}" down --remove-orphans --volumes || true
  else
    docker compose -p "${PROJECT}" down --remove-orphans || true
  fi
  aegis::ok "tore down ${1} (project ${PROJECT})"
}

case "${CLUSTER}" in
  locks|kv) down_one "${CLUSTER}";;
  ""|all)   down_one locks; down_one kv;;
  *) aegis::err "unknown cluster '${CLUSTER}'"; exit 2;;
esac
