#!/usr/bin/env bash
# AEGIS shared shell helpers. Sourced by aegis-up.sh / aegis-down.sh /
# aegis-test.sh / aegis.sh — not meant to be run on its own.
#
# Kept bash-3.2 compatible (macOS /bin/bash): no mapfile, no associative
# arrays, no empty-array expansion under `set -u`.
set -euo pipefail

AEGIS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AEGIS_RUN_DIR="${AEGIS_ROOT}/.aegis-run"
mkdir -p "${AEGIS_RUN_DIR}"

# Auto-load .env (OPENROUTER_API_KEY, AEGIS_AGENT_*, GITHUB_TOKEN, ...) if present.
if [[ -f "${AEGIS_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${AEGIS_ROOT}/.env"
  set +a
fi

# ---- pretty output ----------------------------------------------------------
if [[ -t 1 ]]; then
  _C_RESET=$'\033[0m'; _C_BOLD=$'\033[1m'; _C_DIM=$'\033[2m'
  _C_GREEN=$'\033[32m'; _C_YELLOW=$'\033[33m'; _C_RED=$'\033[31m'; _C_CYAN=$'\033[36m'
else
  _C_RESET=''; _C_BOLD=''; _C_DIM=''; _C_GREEN=''; _C_YELLOW=''; _C_RED=''; _C_CYAN=''
fi
aegis::header() { printf '\n%s== %s ==%s  %s%s%s\n' "${_C_BOLD}${_C_CYAN}" "$*" "${_C_RESET}" "${_C_DIM}" "$(date -u +%H:%M:%SZ)" "${_C_RESET}"; }
aegis::say()  { printf '  %s\n' "$*"; }
aegis::ok()   { printf '  %s✓%s %s\n' "${_C_GREEN}" "${_C_RESET}" "$*"; }
aegis::warn() { printf '  %s!%s %s\n' "${_C_YELLOW}" "${_C_RESET}" "$*" >&2; }
aegis::err()  { printf '  %s✗%s %s\n' "${_C_RED}" "${_C_RESET}" "$*" >&2; }

# ---- cluster config ---------------------------------------------------------
# Sets globals for a cluster: COMPOSE_FILE PROJECT HTTP_BASE GRPC_BASE
# CONTAINER_PREFIX TELEMETRY_OVERLAY. HTTP node ports = HTTP_BASE + 1..5.
aegis::cluster_config() {
  local cluster=$1
  case "${cluster}" in
    locks)
      COMPOSE_FILE="${AEGIS_ROOT}/docker-compose.yml"
      PROJECT="aegis-locks"; HTTP_BASE=8080; GRPC_BASE=7000
      CONTAINER_PREFIX="aegis-node"
      TELEMETRY_OVERLAY="${AEGIS_ROOT}/observability/telemetry.locks.yml" ;;
    kv)
      COMPOSE_FILE="${AEGIS_ROOT}/docker-compose.kv.yml"
      PROJECT="aegis-kv"; HTTP_BASE=8180; GRPC_BASE=7100
      CONTAINER_PREFIX="aegis-kv-node"
      TELEMETRY_OVERLAY="${AEGIS_ROOT}/observability/telemetry.kv.yml" ;;
    *) aegis::err "unknown cluster '${cluster}' (use: locks | kv)"; return 1 ;;
  esac
}

# Build the `docker compose -p .. -f ..` arg array into COMPOSE_ARGS.
# Pass 1 to also layer observability + the Redis telemetry overlay.
aegis::compose_args() {
  local observability=${1:-0}
  COMPOSE_ARGS=( -p "${PROJECT}" -f "${COMPOSE_FILE}" )
  if [[ "${observability}" == "1" ]]; then
    COMPOSE_ARGS+=( -f "${AEGIS_ROOT}/observability/docker-compose.yml" -f "${TELEMETRY_OVERLAY}" )
  fi
}

# Which running container (if any) publishes a given host port.
aegis::port_holder() { docker ps --filter "publish=$1" --format '{{.Names}}' 2>/dev/null | head -1; }

# Warn about occupied host ports; return 1 if any are taken by a container that
# is NOT part of our own compose project (re-running `up` on our own stack just
# recreates those containers, so they are not a real conflict). First arg is our
# project name; the rest are ports.
aegis::check_ports() {
  local own_project=$1; shift
  local rc=0 p line name proj
  for p in "$@"; do
    line="$(docker ps --filter "publish=${p}" --format '{{.Names}}|{{.Label "com.docker.compose.project"}}' 2>/dev/null | head -1)"
    [[ -z "${line}" ]] && continue
    name="${line%%|*}"; proj="${line##*|}"
    [[ "${proj}" == "${own_project}" ]] && continue
    aegis::warn "host port ${p} in use by container '${name}'"; rc=1
  done
  return ${rc}
}

# Poll node /cluster/leader until a leader is reported; echo it, or return 1.
aegis::wait_for_leader() {
  local port=$1 timeout=${2:-120} deadline leader
  deadline=$(( $(date +%s) + timeout ))
  while (( $(date +%s) < deadline )); do
    leader="$(curl -fsS --max-time 2 "http://localhost:${port}/cluster/leader" 2>/dev/null \
      | python3 -c 'import json,sys;print(json.load(sys.stdin).get("leaderId") or "")' 2>/dev/null || true)"
    if [[ -n "${leader}" ]]; then echo "${leader}"; return 0; fi
    sleep 2
  done
  return 1
}

# Print a status report for a cluster: containers, node roles, shared endpoints.
aegis::status() {
  local cluster=$1 i port body role dash_port
  aegis::cluster_config "${cluster}"
  dash_port="${AEGIS_DASHBOARD_PORT:-4400}"
  aegis::header "AEGIS status — cluster=${cluster}"
  echo "  containers (project ${PROJECT}):"
  docker compose -p "${PROJECT}" ps --format '    {{.Name}}  {{.State}}  {{.Status}}' 2>/dev/null || true
  echo "  nodes:"
  for i in 1 2 3 4 5; do
    port=$((HTTP_BASE + i))
    if body="$(curl -fsS --max-time 2 "http://localhost:${port}/cluster/status" 2>/dev/null)"; then
      role="$(printf '%s' "${body}" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("role",""))' 2>/dev/null || true)"
      aegis::ok "node${i}  http://localhost:${port}  role=${role}"
    else
      aegis::warn "node${i}  http://localhost:${port}  unreachable"
    fi
  done
  echo "  endpoints:"
  _probe() { if curl -fsS --max-time 2 -o /dev/null "$1" 2>/dev/null; then aegis::ok "$2  $1"; else aegis::warn "$2  $1 (down)"; fi; }
  _probe "http://localhost:9090/-/healthy"        "prometheus"
  _probe "http://localhost:3000/api/health"       "grafana   "
  _probe "http://localhost:${dash_port}/api/healthz" "dashboard "
  if docker exec aegis-redis redis-cli ping >/dev/null 2>&1; then
    aegis::ok "redis       redis://localhost:6379"
  else
    aegis::warn "redis       redis://localhost:6379 (down)"
  fi
}
