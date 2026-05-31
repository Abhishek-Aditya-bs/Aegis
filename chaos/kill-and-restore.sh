#!/usr/bin/env bash
# Hard-kill a node, observe the cluster heal, restart it. Expected
# classifier output: election_churn or split_brain_risk during the
# transient, then back to none.
#
# Mechanism: `docker kill --signal=SIGKILL` then `docker start`. Storage
# volumes persist so the node rejoins with its old Raft log intact.
#
# Usage:
#   ./kill-and-restore.sh [downtime-seconds] [target-node]
#     defaults: 20s downtime, picks the leader (most disruptive case)
#
# Env:
#   AEGIS_CLUSTER=locks|kv
#   CHAOS_DRY_RUN=1

set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "${ROOT}/lib.sh"

DOWNTIME=${1:-20}
TARGET=${2:-}
SCENARIO="kill-and-restore"

chaos::require_docker
chaos::require_python3

if [[ -z "${TARGET}" ]]; then
    TARGET=$(chaos::find_leader) || { chaos::say "no leader"; exit 1; }
fi
container=$(chaos::container_for "${TARGET}")

chaos::say "target=${TARGET} container=${container} downtime=${DOWNTIME}s"
chaos::scenario_start "${SCENARIO}" \
    "$(printf '{"target":"%s","container":"%s","downtime_seconds":%d}' \
        "${TARGET}" "${container}" "${DOWNTIME}")"

if [[ -n "${CHAOS_DRY_RUN:-}" ]]; then
    chaos::say "dry-run: would 'docker kill ${container}', wait ${DOWNTIME}s, 'docker start ${container}'"
    chaos::scenario_end "${SCENARIO}" "dry_run"
    exit 0
fi

cleanup() { docker start "${container}" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM

docker kill "${container}" >/dev/null
chaos::say "kill issued; sleeping ${DOWNTIME}s before restart"
sleep "${DOWNTIME}"
docker start "${container}" >/dev/null
trap - EXIT INT TERM

chaos::wait_for_leader 30 || true
chaos::scenario_end "${SCENARIO}" "ok"
