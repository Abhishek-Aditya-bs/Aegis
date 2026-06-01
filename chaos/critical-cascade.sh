#!/usr/bin/env bash
# Critical multi-failure cascade for the postmortem drafter demo: slow follower
# *and* a leader partition *and* a kill, all overlapping. Drives the
# classifier into a critical severity and gives the postmortem drafter
# something to chew on.
#
# This is what the demo video runs at minute 4.
#
# Usage:
#   ./critical-cascade.sh
#
# Env:
#   AEGIS_CLUSTER=locks|kv
#   CHAOS_DRY_RUN=1

set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "${ROOT}/lib.sh"

SCENARIO="critical-cascade"

chaos::require_docker
chaos::require_python3

chaos::say "starting critical cascade — this takes about 3 minutes"
chaos::scenario_start "${SCENARIO}" '{"phases":["slow_follower","partition_leader","kill_random"]}'

if [[ -n "${CHAOS_DRY_RUN:-}" ]]; then
    chaos::say "dry-run: would chain slow-follower → partition-leader → kill-and-restore"
    chaos::scenario_end "${SCENARIO}" "dry_run"
    exit 0
fi

# Phase 1: induce slow_follower (classifier should fire warning/critical).
"${ROOT}/slow-follower.sh" 600 45 &
phase1_pid=$!

sleep 20

# Phase 2: while phase 1 is mid-run, partition the leader for 30s.
"${ROOT}/partition-leader.sh" 30

# Phase 3: after the partition heals, kill a non-leader for 15s.
wait "${phase1_pid}" || true
follower=""
leader=$(chaos::find_leader) || true
for n in ${AEGIS_NODES}; do
    if [[ "${n}" != "${leader}" ]]; then follower=${n}; break; fi
done
if [[ -n "${follower}" ]]; then
    "${ROOT}/kill-and-restore.sh" 15 "${follower}"
fi

chaos::wait_for_leader 45 || true
chaos::scenario_end "${SCENARIO}" "ok"
