# shellcheck shell=bash
# AEGIS chaos shared helpers.
#
# Sourced by every scenario script. Provides:
#
#   chaos::say <msg>           - tagged stderr log line
#   chaos::write_event JSON    - append one canonical event to chaos/events.jsonl
#   chaos::find_leader         - print the node id of the current leader
#   chaos::container_for NODE  - print docker container name for NODE
#   chaos::node_iface          - network interface inside the container (default eth0)
#   chaos::scenario_start NAME - emit a scenario_start event
#   chaos::scenario_end NAME RESULT - emit a scenario_end event
#
# Sourcing only — never executed directly.

set -euo pipefail

: "${AEGIS_CLUSTER:=locks}"                # locks | kv
: "${AEGIS_HTTP_PORT_BASE:=8080}"          # locks => 8081..8085, kv => 8181..8185
: "${AEGIS_NODES:=node1 node2 node3 node4 node5}"
: "${CHAOS_EVENTS_FILE:=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/events.jsonl}"

# locks uses host port range 8081..8085, kv uses 8181..8185. Both publish on
# container port 8080 internally — these helpers always go via the host port
# so the operator can run them from outside docker.
chaos::host_port_for() {
    local node_idx=$1
    case "${AEGIS_CLUSTER}" in
        locks) echo $((8080 + node_idx)) ;;
        kv)    echo $((8180 + node_idx)) ;;
        *)     echo "unknown AEGIS_CLUSTER=${AEGIS_CLUSTER}" >&2; return 1 ;;
    esac
}

chaos::container_prefix() {
    case "${AEGIS_CLUSTER}" in
        locks) echo "aegis" ;;
        kv)    echo "aegis-kv" ;;
        *)     echo "unknown AEGIS_CLUSTER=${AEGIS_CLUSTER}" >&2; return 1 ;;
    esac
}

chaos::container_for() {
    local node=$1                                # node1..node5 or kv-node1..kv-node5
    local prefix
    prefix=$(chaos::container_prefix)
    # Strip the "kv-" hostname prefix when running against kv compose.
    local plain="${node#kv-}"
    echo "${prefix}-${plain}"
}

chaos::node_iface() { echo "${AEGIS_NODE_IFACE:-eth0}"; }

chaos::say() { printf '[chaos] %s\n' "$*" >&2; }

chaos::now_iso() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# Append a canonical event to chaos/events.jsonl. The Dashboard (M10) tails
# this file to mark injected faults on the timeline; the M6 classifier ignores
# it (its only source of truth is the AEGIS Redis Streams feed).
#
# Usage: chaos::write_event '{"phase":"start","scenario":"slow-follower",...}'
chaos::write_event() {
    local payload=$1
    mkdir -p "$(dirname "${CHAOS_EVENTS_FILE}")"
    # Inject the wall-clock timestamp + tagging so individual scripts don't
    # have to.
    local stamped
    stamped=$(python3 -c '
import json, os, sys, datetime
p = json.loads(sys.argv[1])
p.setdefault("at", datetime.datetime.now(datetime.timezone.utc).isoformat())
p.setdefault("cluster", os.environ.get("AEGIS_CLUSTER", "locks"))
print(json.dumps(p, sort_keys=True))
' "${payload}")
    printf '%s\n' "${stamped}" >> "${CHAOS_EVENTS_FILE}"
    chaos::say "event ${stamped}"
}

chaos::scenario_start() {
    local scenario=$1; shift || true
    chaos::write_event "$(printf '{"phase":"start","scenario":"%s","args":%s}' "${scenario}" "${1:-null}")"
}

chaos::scenario_end() {
    local scenario=$1
    local result=${2:-ok}
    chaos::write_event "$(printf '{"phase":"end","scenario":"%s","result":"%s"}' "${scenario}" "${result}")"
}

# Curl one node's /cluster/leader endpoint and print the leader's node id.
#
# Falls back through every configured node until one answers — the leader
# might be the *unreachable* one we just disconnected!
chaos::find_leader() {
    local idx=0
    for node in ${AEGIS_NODES}; do
        idx=$((idx + 1))
        local port
        port=$(chaos::host_port_for "${idx}")
        local resp
        if resp=$(curl --max-time 1 -sf "http://localhost:${port}/cluster/leader" 2>/dev/null); then
            # Response shape: {"isLeader": bool, "leaderId": "node3", ...}
            local leader
            leader=$(printf '%s' "${resp}" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("leaderId") or "")' 2>/dev/null || true)
            if [[ -n "${leader}" ]]; then
                printf '%s' "${leader}"
                return 0
            fi
        fi
    done
    # In dry-run mode there may be no live cluster — fall back to a sensible
    # default so the harness can be smoke-tested offline.
    if [[ -n "${CHAOS_DRY_RUN:-}" ]]; then
        printf 'node1'
        return 0
    fi
    return 1
}

chaos::require_docker() {
    if ! command -v docker >/dev/null 2>&1; then
        echo "chaos: docker not found on PATH" >&2
        return 1
    fi
}

chaos::require_python3() {
    if ! command -v python3 >/dev/null 2>&1; then
        echo "chaos: python3 not found on PATH" >&2
        return 1
    fi
}

chaos::require_jq_or_python() { chaos::require_python3; }

# Wait for the cluster to reform a leader after a disruption. Used by every
# script's restore phase so the next chaos invocation sees a stable cluster.
chaos::wait_for_leader() {
    local timeout=${1:-30}
    local deadline=$(( $(date +%s) + timeout ))
    while (( $(date +%s) < deadline )); do
        if chaos::find_leader >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    chaos::say "warning: no leader observed within ${timeout}s"
    return 1
}
