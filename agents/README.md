# AEGIS control-plane agents

Python sidecar containing:

- **`aegis_agents.classifier`** — LangGraph-orchestrated anomaly classifier that consumes the Redis Streams + Prometheus telemetry feed produced by the AEGIS data plane's telemetry pipeline and emits structured `Anomaly` events.
- **`aegis_agents.proposer`** — config-proposer that converts an `Anomaly` into a YAML patch against the AEGIS config repo and opens a GitHub Pull Request.
- **`aegis_agents.postmortem`** — postmortem drafter. Tool-using agent (deterministic template by default; optional LLM-narrated strategy on the **Anthropic Messages SDK** tool-use loop via `--use-claude`) that turns a critical Anomaly into a markdown postmortem and opens a GitHub Issue. (The LLM narration stays out of the data/decision path; a future version could swap in the official `claude-agent-sdk`.)

The data-plane invariant — **the LLM never sits in the request path** — is enforced by construction: this package only consumes the *exported* telemetry surface and only mutates the cluster indirectly, by opening PRs against a versioned config repository or filing Issues.

## Layout

```
agents/
├── pyproject.toml
├── src/aegis_agents/
│   ├── common/        # Anomaly model, telemetry sample types, windowing
│   ├── classifier/    # LangGraph pipeline + heuristic rules + CLI runner
│   ├── proposer/      # config-diff policies + PR publisher + CLI runner
│   └── postmortem/    # bounded tools + drafter + Issue publisher + CLI runner
└── tests/
    ├── fixtures/      # Canned trace JSONs for replay tests
    └── test_*.py
```

## Quickstart

```bash
cd agents
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Replay tests (no network):
pytest -q

# Run classifier against a live Redis (the telemetry pipeline must be enabled on AEGIS nodes):
aegis-classifier \
    --redis-url redis://localhost:6379 \
    --stream aegis.events \
    --prometheus-url http://localhost:8081/actuator/prometheus \
    --window-seconds 30

# Drive the proposer in dry-run mode (no GitHub call) from a JSON anomaly:
echo '{"kind":"slow_follower","severity":"warning","evidence":{"follower":"node3","max_lag":420}, "suggested_action_class":"raise_heartbeat_interval","observed_at":"2026-05-26T12:00:00Z","window_seconds":30}' \
    | aegis-proposer --dry-run --config-path ../config-repo/aegis-cluster.yml

# Draft a postmortem from a canned trace (deterministic template strategy):
echo '{"kind":"slow_follower","severity":"critical","evidence":{"follower":"node3","max_lag":650}, "suggested_action_class":"raise_heartbeat_interval","observed_at":"2026-05-26T12:00:30Z","window_seconds":60}' \
    | aegis-postmortem --dry-run --trace-file tests/fixtures/critical_cascade.json
```

## Configuration

| Env / CLI flag | Description |
|---|---|
| `--redis-url` / `AEGIS_AGENT_REDIS_URL` | Redis Streams endpoint produced by the telemetry pipeline |
| `--stream` / `AEGIS_AGENT_STREAM` | Stream key (default `aegis.events`) |
| `--prometheus-url` / `AEGIS_AGENT_PROM_URL` | A single `/actuator/prometheus` endpoint (any node) |
| `--window-seconds` | Aggregation window for the classifier (default 30s) |
| `--github-token` / `GITHUB_TOKEN` | PAT for the proposer + postmortem; only required outside dry-run |
| `--config-repo` / `AEGIS_AGENT_CONFIG_REPO` | `owner/repo` of the AEGIS config repo (proposer) |
| `--config-path` | Path *inside the repo* of the YAML file to patch (proposer) |
| `--issues-repo` / `AEGIS_AGENT_ISSUES_REPO` | `owner/repo` of the GitHub repo for postmortem issues (postmortem) |
| `--use-claude` (postmortem only) | Use the optional LLM-narrated `ClaudeAgentDraftStrategy` (Anthropic Messages SDK tool-use loop) instead of the deterministic template; needs the optional `anthropic` extra (`pip install -e ".[claude]"`) + `ANTHROPIC_API_KEY` |
| `--model` / `AEGIS_AGENT_MODEL` (postmortem only) | Model id for `--use-claude` (default `claude-opus-4-8`) |
| `--trace-file` (postmortem only) | Replay telemetry from a JSON trace instead of Redis |
| `--dry-run` | Skip GitHub interaction; print the payload to stdout |

## Anomaly model

```python
class Anomaly:
    kind:     Literal["slow_follower","lease_starvation","clock_skew",
                       "split_brain_risk","election_churn","none"]
    severity: Literal["info","warning","critical"]
    evidence: dict[str, Any]
    suggested_action_class: str
    observed_at: datetime
    window_seconds: float
```

The classifier emits one `Anomaly` per window. The proposer is idempotent: if a PR for the same anomaly kind already exists on the configured branch prefix, it reports `no_change` and exits 0.
