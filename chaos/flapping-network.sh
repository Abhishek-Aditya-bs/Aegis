#!/usr/bin/env bash
# Repeatedly disconnect + reconnect a node from the cluster network.
# Expected classifier output: election_churn (term changes spike as
# followers oscillate between reachable and not).
#
# Mechanism: docker network disconnect/connect on a fixed interval. The
# disrupted node keeps storage so its log isn't lost — just its peers.
#
# Usage:
#   ./flapping-network.sh [period-seconds] [cycles] [target-node]
#     defaults: 8s on, 8s off; 4 cycles; picks a random follower
#
# Env:
#   AEGIS_CLUSTER=locks|kv
#   AEGIS_NETWORK=<name>           default aegis_default (locks) / aegis_kv-default (kv)
#   CHAOS_DRY_RUN=1

set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "${ROOT}/lib.sh"

PERIOD=${1:-8}
CYCLES=${2:-4}
TARGET=${3:-}
SCENARIO="flapping-network"

: "${AEGIS_NETWORK:=$( [[ "${AEGIS_CLUSTER}" == "kv" ]] && echo "aegis_kv-default" || echo "aegis_default" )}"

chaos::require_docker
chaos::require_python3

if [[ -z "${TARGET}" ]]; then
    leader=$(chaos::find_leader) || { chaos::say "no leader"; exit 1; }
    for n in ${AEGIS_NODES}; do
        if [[ "${n}" != "${leader}" ]]; then TARGET=${n}; break; fi
    done
fi
container=$(chaos::container_for "${TARGET}")

chaos::say "target=${TARGET} container=${container} network=${AEGIS_NETWORK} period=${PERIOD}s cycles=${CYCLES}"
chaos::scenario_start "${SCENARIO}" \
    "$(printf '{"target":"%s","container":"%s","network":"%s","period_seconds":%d,"cycles":%d}' \
        "${TARGET}" "${container}" "${AEGIS_NETWORK}" "${PERIOD}" "${CYCLES}")"

if [[ -n "${CHAOS_DRY_RUN:-}" ]]; then
    chaos::say "dry-run: would alternate 'docker network disconnect/connect' for ${CYCLES} cycles of ${PERIOD}s"
    chaos::scenario_end "${SCENARIO}" "dry_run"
    exit 0
fi

cleanup() { docker network connect "${AEGIS_NETWORK}" "${container}" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM

for ((i = 1; i <= CYCLES; i++)); do
    chaos::say "cycle ${i}/${CYCLES}: disconnect"
    docker network disconnect "${AEGIS_NETWORK}" "${container}"
    sleep "${PERIOD}"
    chaos::say "cycle ${i}/${CYCLES}: reconnect"
    docker network connect "${AEGIS_NETWORK}" "${container}"
    sleep "${PERIOD}"
done
trap - EXIT INT TERM

chaos::wait_for_leader 30 || true
chaos::scenario_end "${SCENARIO}" "ok"
