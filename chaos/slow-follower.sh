#!/usr/bin/env bash
# Inject latency on a single follower's network interface. Expected
# classifier output: slow_follower (warning → critical as latency rises).
#
# Mechanism: `tc qdisc add netem delay <ms>` shapes egress on the
# container's eth0. Requires iproute2 in the image — the chaos Dockerfile
# tweak adds it.
#
# Usage:
#   ./slow-follower.sh [delay-ms] [duration-seconds] [follower-id]
#     defaults: 500ms, 60s, picks a non-leader at random
#
# Env:
#   AEGIS_CLUSTER=locks|kv         default locks
#   AEGIS_NODE_IFACE=eth0          interface inside the container
#   CHAOS_DRY_RUN=1                print and exit

set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "${ROOT}/lib.sh"

DELAY_MS=${1:-500}
DURATION=${2:-60}
FOLLOWER=${3:-}
SCENARIO="slow-follower"

chaos::require_docker
chaos::require_python3

if [[ -z "${FOLLOWER}" ]]; then
    leader=$(chaos::find_leader) || { chaos::say "no leader"; exit 1; }
    # Pick the first node that isn't the leader.
    for n in ${AEGIS_NODES}; do
        if [[ "${n}" != "${leader}" ]]; then FOLLOWER=${n}; break; fi
    done
fi
container=$(chaos::container_for "${FOLLOWER}")
iface=$(chaos::node_iface)

chaos::say "follower=${FOLLOWER} container=${container} iface=${iface} delay=${DELAY_MS}ms duration=${DURATION}s"
chaos::scenario_start "${SCENARIO}" \
    "$(printf '{"follower":"%s","container":"%s","delay_ms":%d,"duration_seconds":%d}' \
        "${FOLLOWER}" "${container}" "${DELAY_MS}" "${DURATION}")"

if [[ -n "${CHAOS_DRY_RUN:-}" ]]; then
    chaos::say "dry-run: would 'tc qdisc add dev ${iface} root netem delay ${DELAY_MS}ms' for ${DURATION}s"
    chaos::scenario_end "${SCENARIO}" "dry_run"
    exit 0
fi

cleanup() {
    docker exec "${container}" tc qdisc del dev "${iface}" root 2>/dev/null || true
}
trap cleanup EXIT INT TERM

docker exec "${container}" tc qdisc add dev "${iface}" root netem delay "${DELAY_MS}ms"
chaos::say "latency injected; sleeping ${DURATION}s"
sleep "${DURATION}"
cleanup
trap - EXIT INT TERM

chaos::wait_for_leader 30 || true
chaos::scenario_end "${SCENARIO}" "ok"
