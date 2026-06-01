#!/usr/bin/env bash
# Run AEGIS test suites. Interactive by default (gum) when launched with no flags
# on a terminal; pass flags to script it in CI.
#
#   ./aegis-test.sh                      # interactive picker (LLM y/n, benchmark scope, cost)
#   ./aegis-test.sh --fast               # agents + benchmark baseline + chaos (offline, $0)
#   ./aegis-test.sh --all                # + java reactor
#   ./aegis-test.sh --llm-bench --sample 5   # LLM root-cause on 5 incidents (cheap)
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=aegis-lib.sh
source "${SCRIPT_DIR}/aegis-lib.sh"
set +e   # run every selected suite; never abort early on a failure

RUN_AGENTS=0; RUN_CHAOS=0; RUN_BENCH=0; RUN_JAVA=0; RUN_LLM=0; RUN_LLM_BENCH=0
SAMPLE=0            # 0 = full corpus (33); N = first N incidents (caps LLM cost)
INTERACTIVE=0; ANY_FLAG=0

usage() {
  cat <<EOF
Usage: ./aegis-test.sh [flags]
  (no flags)     interactive picker (gum) on a TTY, else --fast
  --fast         agents + benchmark baseline + chaos dry-run  (offline, \$0)
  --agents       agents pytest
  --bench        ConsensusOps-Bench deterministic baseline    (offline, \$0)
  --chaos        chaos dry-run smoke (6 scenarios)
  --java         mvn -B verify (slow)
  --llm          postmortem smoke via OpenRouter (1 LLM call)
  --llm-bench    root-cause benchmark via OpenRouter (LLM; cost scales with corpus)
  --sample N     with --llm-bench: only the first N incidents (0 = full 33)
  --all          agents + bench + chaos + java
  -h, --help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --fast) RUN_AGENTS=1; RUN_BENCH=1; RUN_CHAOS=1; ANY_FLAG=1;;
    --agents) RUN_AGENTS=1; ANY_FLAG=1;;
    --bench) RUN_BENCH=1; ANY_FLAG=1;;
    --chaos) RUN_CHAOS=1; ANY_FLAG=1;;
    --java) RUN_JAVA=1; ANY_FLAG=1;;
    --llm) RUN_LLM=1; ANY_FLAG=1;;
    --llm-bench) RUN_LLM_BENCH=1; ANY_FLAG=1;;
    --sample) SAMPLE="${2:-0}"; shift;;
    --all) RUN_AGENTS=1; RUN_BENCH=1; RUN_CHAOS=1; RUN_JAVA=1; ANY_FLAG=1;;
    --interactive) INTERACTIVE=1;;
    -h|--help) usage; exit 0;;
    *) aegis::err "unknown arg: $1"; usage; exit 2;;
  esac; shift
done

PY="${AEGIS_ROOT}/agents/.venv/bin/python"
if [[ ! -x "${PY}" ]]; then
  aegis::err "agents venv missing. Create it: (cd agents && python3 -m venv .venv && .venv/bin/pip install -e '.[dev]')"
  exit 1
fi

# Cost estimate: $1 = number of LLM calls. Upper-bound ballpark.
TOKENS_PER_CALL=4500
USD_PER_MTOK=0.30   # conservative blended rate for a cheap Gemini-Flash-class model
est_cost() { awk -v n="$1" -v t="${TOKENS_PER_CALL}" -v r="${USD_PER_MTOK}" 'BEGIN{printf "%.3f", n*t*r/1000000}'; }

# Go interactive when no suite flags were given, we are on a TTY, and gum exists.
if [[ "${ANY_FLAG}" == "0" && "${INTERACTIVE}" == "0" && -t 0 ]] && command -v gum >/dev/null 2>&1; then
  INTERACTIVE=1
fi

if [[ "${INTERACTIVE}" == "1" ]]; then
  command -v gum >/dev/null 2>&1 || { aegis::err "interactive mode needs gum (brew install gum)"; exit 1; }
  aegis::header "AEGIS test picker"
  sel="$(gum choose --no-limit --selected='agents,benchmark,chaos' \
        --header 'Offline suites (space toggles, enter confirms) — all free, no LLM' \
        agents benchmark chaos java)"
  echo "${sel}" | grep -qx agents    && RUN_AGENTS=1
  echo "${sel}" | grep -qx benchmark && RUN_BENCH=1
  echo "${sel}" | grep -qx chaos     && RUN_CHAOS=1
  echo "${sel}" | grep -qx java      && RUN_JAVA=1

  if gum confirm 'Also run LLM-backed tests via OpenRouter? (costs a few cents)'; then
    if [[ -z "${OPENROUTER_API_KEY:-}" ]]; then
      aegis::warn "OPENROUTER_API_KEY not set (copy .env.example -> .env) — skipping LLM tests"
    else
      scope="$(gum choose --header 'Root-cause benchmark scope (cost scales with incidents)' \
              'sample - 5 incidents (cheapest)' 'sample - 10 incidents' 'full - 33 incidents')"
      case "${scope}" in
        *"5 inc"*)  SAMPLE=5 ;;
        *"10 inc"*) SAMPLE=10 ;;
        *)          SAMPLE=0 ;;
      esac
      n_inc=${SAMPLE}; [[ "${n_inc}" == "0" ]] && n_inc=33
      calls=$(( n_inc + 1 + 3 ))   # rag-per-incident + ping + postmortem tool loop
      aegis::say "model          : ${AEGIS_AGENT_MODEL:-google/gemini-2.0-flash-001}"
      aegis::say "LLM calls      : ~${calls}  (root-cause on ${n_inc} incidents + 1 postmortem)"
      aegis::say "estimated cost : ~\$$(est_cost ${calls})  (upper bound; assumes ~\$${USD_PER_MTOK}/1M tokens — your model may be cheaper)"
      if gum confirm 'Proceed with the LLM tests?'; then RUN_LLM=1; RUN_LLM_BENCH=1; else aegis::warn "LLM tests skipped"; fi
    fi
  fi
fi

# Nothing selected (non-interactive, no flags, no TTY) → fast offline default.
if [[ "${RUN_AGENTS}${RUN_BENCH}${RUN_CHAOS}${RUN_JAVA}${RUN_LLM}${RUN_LLM_BENCH}" == "000000" ]]; then
  RUN_AGENTS=1; RUN_BENCH=1; RUN_CHAOS=1
fi

PASS=0; FAIL=0; FAILED_NAMES=""
record() { if [[ "$1" -eq 0 ]]; then PASS=$((PASS+1)); aegis::ok "$2"; else FAIL=$((FAIL+1)); FAILED_NAMES="${FAILED_NAMES} ${2}"; aegis::err "$2"; fi; }

if [[ "${RUN_AGENTS}" == "1" ]]; then
  aegis::header "agents - pytest"
  ( cd "${AEGIS_ROOT}/agents" && "${PY}" -m pytest -q ); record $? "agents pytest"
fi
if [[ "${RUN_BENCH}" == "1" ]]; then
  aegis::header "ConsensusOps-Bench - deterministic baseline (offline)"
  "${PY}" "${AEGIS_ROOT}/benchmark/run.py"; record $? "benchmark baseline"
fi
if [[ "${RUN_CHAOS}" == "1" ]]; then
  aegis::header "chaos - dry-run smoke"
  rc=0
  for s in partition-leader slow-follower clock-skew kill-and-restore flapping-network critical-cascade; do
    CHAOS_DRY_RUN=1 bash "${AEGIS_ROOT}/chaos/${s}.sh" >/dev/null 2>&1 || rc=1
  done
  record ${rc} "chaos dry-run (6 scenarios)"
fi
if [[ "${RUN_LLM}" == "1" ]]; then
  aegis::header "LLM postmortem smoke - OpenRouter (${AEGIS_AGENT_MODEL:-google/gemini-2.0-flash-001})"
  if [[ -z "${OPENROUTER_API_KEY:-}" ]]; then
    aegis::warn "OPENROUTER_API_KEY not set — skipped"
  else
    echo '{"kind":"slow_follower","severity":"critical","evidence":{"follower":"node3","max_lag":650},"suggested_action_class":"raise_heartbeat_interval","observed_at":"2026-06-01T12:00:30Z","window_seconds":60}' \
      | "${PY}" -m aegis_agents.postmortem.runner --use-llm --provider openrouter --dry-run \
          --trace-file "${AEGIS_ROOT}/agents/tests/fixtures/critical_cascade.json" >/dev/null
    record $? "postmortem via OpenRouter"
  fi
fi
if [[ "${RUN_LLM_BENCH}" == "1" ]]; then
  n_inc=${SAMPLE}; [[ "${n_inc}" == "0" ]] && n_inc=33
  aegis::header "ConsensusOps-Bench - LLM root-cause via OpenRouter (${n_inc} incidents)"
  if [[ -z "${OPENROUTER_API_KEY:-}" ]]; then
    aegis::warn "OPENROUTER_API_KEY not set — skipped"
  else
    "${PY}" "${AEGIS_ROOT}/benchmark/run.py" --diagnoser rag --provider openrouter \
        --model "${AEGIS_AGENT_MODEL:-google/gemini-2.0-flash-001}" --limit "${SAMPLE}"
    record $? "benchmark rag (${n_inc} incidents)"
  fi
fi
if [[ "${RUN_JAVA}" == "1" ]]; then
  aegis::header "java - mvn -B verify (slow)"
  ( cd "${AEGIS_ROOT}" && mvn -B -q verify ); record $? "mvn verify"
fi

aegis::header "summary"
aegis::say "passed: ${PASS}    failed: ${FAIL}"
if [[ "${FAIL}" -gt 0 ]]; then aegis::err "failed:${FAILED_NAMES}"; exit 1; fi
aegis::ok "all selected suites passed"
