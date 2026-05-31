#!/usr/bin/env bash
# Partition the current leader from the rest of the cluster, observe the
# re-election, then reconnect. Expected classifier output: split_brain_risk
# during the partition (two leaders briefly visible) and/or election_churn.
#
# Mechanism: `docker network disconnect` is the cleanest "hard partition"
# primitive available without modifying the compose stack. It's reversible
# (`docker network connect`) and doesn't require any extra capabilities or
# image packages.
#
# Usage:
#   ./partition-leader.sh [duration-seconds]
#
# Env:
#   AEGIS_CLUSTER=locks|kv         default locks
#   AEGIS_NETWORK=<name>           default aegis_default (locks) / aegis_kv-default (kv)
#   CHAOS_DRY_RUN=1                print what would happen and exit 0

set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "${ROOT}/lib.sh"

DURATION=${1:-45}
SCENARIO="partition-leader"

: "${AEGIS_NETWORK:=$( [[ "${AEGIS_CLUSTER}" == "kv" ]] && echo "aegis_kv-default" || echo "aegis_default" )}"

chaos::require_docker
chaos::require_python3

leader=$(chaos::find_leader) || {
    chaos::say "no leader reachable — abort"
    exit 1
}
container=$(chaos::container_for "${leader}")

chaos::say "leader=${leader} container=${container} network=${AEGIS_NETWORK} duration=${DURATION}s"
chaos::scenario_start "${SCENARIO}" \
    "$(printf '{"leader":"%s","container":"%s","network":"%s","duration_seconds":%d}' \
        "${leader}" "${container}" "${AEGIS_NETWORK}" "${DURATION}")"

if [[ -n "${CHAOS_DRY_RUN:-}" ]]; then
    chaos::say "dry-run: would 'docker network disconnect ${AEGIS_NETWORK} ${container}' then reconnect after ${DURATION}s"
    chaos::scenario_end "${SCENARIO}" "dry_run"
    exit 0
fi

trap 'docker network connect "${AEGIS_NETWORK}" "${container}" >/dev/null 2>&1 || true' EXIT INT TERM
docker network disconnect "${AEGIS_NETWORK}" "${container}"
chaos::say "partition injected; sleeping ${DURATION}s for re-election to settle"
sleep "${DURATION}"
docker network connect "${AEGIS_NETWORK}" "${container}"
trap - EXIT INT TERM

chaos::say "partition healed; waiting for cluster to stabilise"
chaos::wait_for_leader 30 || true
chaos::scenario_end "${SCENARIO}" "ok"
