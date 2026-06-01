#!/usr/bin/env bash
# Bring up an AEGIS stack: a 5-node Raft cluster (locks|kv) + (by default)
# observability (Prometheus/Grafana/Redis + the Redis telemetry feed) + the
# operator dashboard. Reports what's running and the cluster's leader.
#
#   ./aegis-up.sh --cluster kv
#   ./aegis-up.sh --cluster locks --no-dashboard
#   ./aegis-up.sh                 # prompts for the cluster via gum
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=aegis-lib.sh
source "${SCRIPT_DIR}/aegis-lib.sh"

CLUSTER=""; OBSERVABILITY=1; DASHBOARD=1; BUILD=1; FORCE=0
DASH_PORT="${AEGIS_DASHBOARD_PORT:-4400}"

usage() {
  cat <<EOF
Usage: ./aegis-up.sh [--cluster locks|kv] [options]
  --cluster locks|kv    which 5-node cluster to boot (prompts via gum if omitted)
  --no-observability    skip Prometheus + Grafana + Redis (and the telemetry feed)
  --no-dashboard        skip the operator dashboard
  --no-build            reuse existing images (skip docker build)
  --force               boot even if host ports look occupied
  -h, --help            this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cluster) CLUSTER="${2:-}"; shift 2;;
    --no-observability) OBSERVABILITY=0; shift;;
    --no-dashboard) DASHBOARD=0; shift;;
    --no-build) BUILD=0; shift;;
    --force) FORCE=1; shift;;
    -h|--help) usage; exit 0;;
    *) aegis::err "unknown arg: $1"; usage; exit 2;;
  esac
done

if [[ -z "${CLUSTER}" ]]; then
  if command -v gum >/dev/null 2>&1 && [[ -t 0 ]]; then
    CLUSTER="$(gum choose --header 'Which AEGIS cluster?' locks kv)"
  else
    CLUSTER="locks"; aegis::warn "no --cluster and no TTY/gum; defaulting to 'locks'"
  fi
fi

aegis::cluster_config "${CLUSTER}"
aegis::compose_args "${OBSERVABILITY}"
aegis::header "AEGIS up — cluster=${CLUSTER} observability=${OBSERVABILITY} dashboard=${DASHBOARD}"

# Preflight: host-port collisions (the lock cluster clashes if something else
# holds 8081-8085; the KV cluster uses 8181-8185).
CHECK_PORTS=()
for i in 1 2 3 4 5; do CHECK_PORTS+=( $((HTTP_BASE + i)) $((GRPC_BASE + i)) ); done
if [[ "${OBSERVABILITY}" == "1" ]]; then CHECK_PORTS+=( 9090 3000 6379 ); fi
if [[ "${DASHBOARD}" == "1" ]]; then CHECK_PORTS+=( "${DASH_PORT}" ); fi
if ! aegis::check_ports "${PROJECT}" "${CHECK_PORTS[@]}"; then
  if [[ "${FORCE}" == "1" ]]; then
    aegis::warn "continuing despite occupied ports (--force)"
  else
    aegis::err "the occupied host ports above will make 'docker compose up' fail."
    aegis::err "free them, choose the other cluster, or re-run with --force."
    exit 1
  fi
fi

# Boot the cluster (+ observability + telemetry overlay when enabled).
aegis::say "docker compose ${COMPOSE_ARGS[*]} up -d$([[ "${BUILD}" == "1" ]] && echo ' --build')"
if [[ "${BUILD}" == "1" ]]; then
  docker compose "${COMPOSE_ARGS[@]}" up -d --build
else
  docker compose "${COMPOSE_ARGS[@]}" up -d
fi

FIRST_PORT=$((HTTP_BASE + 1))
aegis::say "waiting for a leader on http://localhost:${FIRST_PORT} (up to 120s)..."
if leader="$(aegis::wait_for_leader "${FIRST_PORT}" 120)"; then
  aegis::ok "cluster healthy — leader=${leader}"
else
  aegis::warn "no leader observed yet — still electing? check: docker compose -p ${PROJECT} logs"
fi

# Operator dashboard (Node/Express, host-side).
if [[ "${DASHBOARD}" == "1" ]]; then
  if command -v node >/dev/null 2>&1; then
    if [[ ! -d "${AEGIS_ROOT}/dashboard/node_modules" ]]; then
      aegis::say "installing dashboard deps (npm install)..."
      ( cd "${AEGIS_ROOT}/dashboard" && npm install --silent )
    fi
    if [[ -f "${AEGIS_RUN_DIR}/dashboard.pid" ]]; then
      kill "$(cat "${AEGIS_RUN_DIR}/dashboard.pid")" 2>/dev/null || true
    fi
    AEGIS_CLUSTER="${CLUSTER}" AEGIS_DASHBOARD_PORT="${DASH_PORT}" \
      nohup node "${AEGIS_ROOT}/dashboard/server.js" >"${AEGIS_RUN_DIR}/dashboard.log" 2>&1 &
    echo $! >"${AEGIS_RUN_DIR}/dashboard.pid"
    echo "${CLUSTER}" >"${AEGIS_RUN_DIR}/cluster"
    sleep 1
    aegis::ok "dashboard pid=$(cat "${AEGIS_RUN_DIR}/dashboard.pid") → http://localhost:${DASH_PORT}"
  else
    aegis::warn "node not on PATH; skipping dashboard"
  fi
fi

aegis::status "${CLUSTER}"

aegis::header "URLs"
aegis::say "dashboard   http://localhost:${DASH_PORT}"
[[ "${OBSERVABILITY}" == "1" ]] && aegis::say "grafana     http://localhost:3000  (admin/admin)"
[[ "${OBSERVABILITY}" == "1" ]] && aegis::say "prometheus  http://localhost:9090"
aegis::say "node1 API   http://localhost:${FIRST_PORT}/cluster/status"
aegis::say "tear down   ./aegis-down.sh --cluster ${CLUSTER}"
