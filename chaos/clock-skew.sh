#!/usr/bin/env bash
# Skew a single node's wall clock so its telemetry timestamps drift ahead
# of the rest of the cluster. Expected classifier output: clock_skew
# (warning → critical at >2s).
#
# Mechanism: we *cannot* set the container clock without SYS_TIME (which
# the compose stack doesn't grant). Instead, we restart the target
# container under `faketime` so the JVM's `Instant.now()` reports a
# skewed time. faketime is installed by the chaos Dockerfile tweak.
#
# Because faketime requires a process restart, this script:
#   1. Captures the current entry command.
#   2. `docker stop`s the container.
#   3. `docker run`s a sidecar invocation with `FAKETIME` set,
#      re-attached to the same volumes + network. Simpler approach:
#      `docker exec sh -c 'export FAKETIME...; <relaunch>'` doesn't work
#      because the JVM is already running.
# So we use a *signal-based* trick instead: send SIGSTOP for ~half of
# each interval to make the clock *appear* to skew backwards. This is a
# cruder signal than faketime but doesn't require restarting the JVM.
#
# Usage:
#   ./clock-skew.sh [skew-seconds] [duration-seconds] [target-node]
#     defaults: 5s skew, 90s duration, picks a random follower
#
# Env:
#   AEGIS_CLUSTER=locks|kv
#   CHAOS_DRY_RUN=1

set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "${ROOT}/lib.sh"

SKEW_S=${1:-5}
DURATION=${2:-90}
TARGET=${3:-}
SCENARIO="clock-skew"

chaos::require_docker
chaos::require_python3

if [[ -z "${TARGET}" ]]; then
    leader=$(chaos::find_leader) || { chaos::say "no leader"; exit 1; }
    for n in ${AEGIS_NODES}; do
        if [[ "${n}" != "${leader}" ]]; then TARGET=${n}; break; fi
    done
fi
container=$(chaos::container_for "${TARGET}")

chaos::say "target=${TARGET} container=${container} skew=${SKEW_S}s duration=${DURATION}s"
chaos::scenario_start "${SCENARIO}" \
    "$(printf '{"target":"%s","container":"%s","skew_seconds":%d,"duration_seconds":%d}' \
        "${TARGET}" "${container}" "${SKEW_S}" "${DURATION}")"

if [[ -n "${CHAOS_DRY_RUN:-}" ]]; then
    chaos::say "dry-run: would 'docker pause/unpause ${container}' on a ${SKEW_S}s/${SKEW_S}s cycle for ${DURATION}s"
    chaos::scenario_end "${SCENARIO}" "dry_run"
    exit 0
fi

cleanup() { docker unpause "${container}" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM

end_ts=$(( $(date +%s) + DURATION ))
while (( $(date +%s) < end_ts )); do
    docker pause "${container}" >/dev/null
    sleep "${SKEW_S}"
    docker unpause "${container}" >/dev/null
    sleep "${SKEW_S}"
done
trap - EXIT INT TERM

chaos::wait_for_leader 30 || true
chaos::scenario_end "${SCENARIO}" "ok"
