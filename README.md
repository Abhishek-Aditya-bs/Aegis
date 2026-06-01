<div align="center">

# AEGIS

**Self-Healing Distributed Coordination Service**

Raft-grade locks, leases, and configuration — with an LLM operations agent confined to the
control plane. It observes, recommends, and writes the postmortems; it never touches the request path.

[Website](https://aegis-controlplane-website.pages.dev) &nbsp;·&nbsp; [Benchmark](./benchmark/README.md) &nbsp;·&nbsp; [Agents](./agents/README.md) &nbsp;·&nbsp; [Observability](./observability/README.md)

</div>

<p align="center">
  <img src="docs/diagrams/halftone-banner.svg" alt="AEGIS" width="820">
</p>

<p align="center">
  <img src="docs/screenshots/01-dashboard-overview.png" alt="AEGIS operator dashboard — live 5-node topology, chaos overlay, SSE telemetry stream, and critical anomaly signals during an injected slow-follower fault" width="860">
  <br><sub><em>The operator dashboard (localhost:4400) during a live slow-follower fault: leader highlighted, chaos overlay, SSE telemetry tail, and critical anomaly signals — a read-only view of the telemetry surface. <a href="#screenshots">More below.</a></em></sub>
</p>

<p align="center">
  <img src="docs/diagrams/architecture.svg" alt="AEGIS architecture: data plane, telemetry surface, control plane" width="820">
</p>

## Overview

AEGIS is a ZooKeeper / etcd / Chubby-class coordination service: distributed locks with fencing
tokens, session leases, and a versioned key-value configuration store — all backed by
[Apache Ratis](https://ratis.apache.org/) (Raft) across a five-node cluster. On top of it runs a
Python operations agent that reads the cluster's exported telemetry, classifies anomalies, and
proposes fixes.

The defining constraint is structural:

> **The LLM never sits in the request path.** Consensus correctness depends on every replica
> applying the same log entry deterministically; a non-deterministic model in that path would
> break it. The agent therefore lives in a separate control plane, consumes only exported
> telemetry, and its sole way to change the cluster is a GitHub Pull Request that a human merges.
> This is the project's load-bearing invariant (ADR-001).

## How it fits together

Two planes share a *telemetry* surface, never a *mutation* surface.

```
  DATA PLANE  (Java 25, no LLM)                      CONTROL PLANE  (Python)
  -----------------------------                      -----------------------
  gRPC clients                                        classifier     (LangGraph + heuristics)
      | lock / lease / kv                                  | Anomaly {kind, severity, evidence}
      v                                                     +--> proposer       --> GitHub PR  (config)
  Lock / Kv gRPC services                                   +--> postmortem     --> GitHub Issue
      v                                                            (OpenRouter LLM, opt-in)
  Lock / Kv state machines  --exports-->  Prometheus + Redis Streams  --reads-->  the agent
      v                                       (telemetry surface)                      |
  Apache Ratis -- 5-node Raft                                                 human reviewer merges
```

The data plane only ever *exports* telemetry; the control plane only ever *reads* it. The single
path from agent back to cluster is a human-reviewed PR against [`config-repo/`](./config-repo/),
picked up on the next config rotation.

## Modules

| Module | What it is |
|---|---|
| **Raft core** | Apache Ratis + Spring Boot; a 4-method `AegisStateMachine` abstraction, leader election and failover under integration test |
| **Locks + leases** | Chubby-style sessions and distributed locks over Raft; fencing token = Raft log index; lease expiry via a replicated tick |
| **Config store** | etcd-style versioned key-value: per-key history, tombstones, prefix range, and prefix watches |
| **Client SDKs** | Mirror-image Java + Python clients: multi-endpoint failover, auto-renewing leases, scoped locks, resilient watches |
| **Telemetry** | Prometheus metrics (pull) + Redis Streams events (push) + a provisioned Grafana dashboard |
| **Classifier** | LangGraph pipeline over the telemetry feed; five deterministic heuristic rules decide the anomaly (the LLM does not) |
| **Proposer** | Turns an anomaly into a YAML patch, gated by a deterministic safety envelope, opened as an idempotent GitHub PR |
| **Postmortem** | Tool-using drafter (four read-only telemetry tools); deterministic template by default, optional LLM narration |
| **Chaos harness** | Bash fault injectors (`tc netem`, `docker network`, `docker pause`); `chaos/events.jsonl` is the canonical timeline |
| **Dashboard** | Express proxy + single-page UI: live topology, SSE telemetry tail, chaos overlay (read-only) |

Later additions are woven into the proposer and postmortem flows: **counterfactual sandbox verification**, a
**static safety envelope**, and **ranked root-cause diagnosis** (the [benchmark](./benchmark/README.md) corpus).

## Tech stack

| Layer | Technologies |
|---|---|
| **Consensus / data plane** | Java 25 · [Apache Ratis](https://ratis.apache.org/) (Raft) · Spring Boot · gRPC + Protocol Buffers · Maven |
| **Control-plane agents** | Python 3.10+ · LangGraph · OpenRouter (LLM, default provider) · pytest |
| **Telemetry & observability** | Prometheus · Grafana · Redis Streams · Micrometer |
| **Client SDKs** | Java + Python — multi-endpoint failover, auto-renewing leases, resilient watches |
| **Operator dashboard** | Node.js · Express · Tailwind CSS · Server-Sent Events |
| **Chaos harness** | Bash · `tc`/`netem` · `docker network` / `docker pause` |
| **Packaging & infra** | Docker + Docker Compose v2 |
| **Benchmark** | ConsensusOps-Bench — 33 labelled Raft incidents (Python) |
| **Paper & site** | LaTeX (TikZ / pgfplots) · static marketing site on Cloudflare Pages |

## Quick start

**Prerequisites:** Docker + Compose v2. For the agents and test suites: Python 3.10+. The
interactive launcher uses [`gum`](https://github.com/charmbracelet/gum) (`brew install gum`) —
optional; the scripts work without it.

```bash
# Interactive launcher — pick an action (up / down / test) and a cluster (locks | kv)
./aegis.sh

# Or drive it directly:
./aegis-up.sh   --cluster kv      # KV config store : HTTP 8181-8185, gRPC 7101-7105
./aegis-up.sh   --cluster locks   # locks + leases  : HTTP 8081-8085, gRPC 7001-7005
./aegis-down.sh --cluster all     # tear everything down (add --volumes to wipe Raft state)

# Test suites — interactive picker (offline vs LLM, benchmark scope, cost estimate):
./aegis-test.sh
```

`aegis-up.sh` brings up the five-node cluster plus observability (Prometheus / Grafana / Redis) and
the dashboard, wires the Redis telemetry feed, runs a host-port preflight, and waits for a leader.
The first build compiles the Java image (multi-arch JDK 25) and takes a few minutes; later boots
are fast.

Once up: **dashboard** http://localhost:4400 · **Grafana** http://localhost:3000 (admin / admin) ·
**Prometheus** http://localhost:9090.

### Inspect the cluster

```bash
curl -s http://localhost:8181/cluster/status | jq   # role, term, leader, applied index
curl -s http://localhost:8181/cluster/leader | jq
```

### Drive it with grpcurl

```bash
# Locks: create a session, then acquire a lock (substitute the session id)
grpcurl -plaintext -d '{"ttl_ms": 15000}' localhost:7001 aegis.locks.v1.LockService/CreateSession
grpcurl -plaintext -d '{"name": "/db/leader", "session_id": "<SESSION_ID>"}' \
    localhost:7001 aegis.locks.v1.LockService/AcquireLock

# KV: linearizable put / get, and a prefix watch (survives leader failover)
grpcurl -plaintext -d '{"key": "/cfg/leader", "value": "bm9kZTE="}' localhost:7101 aegis.kv.v1.KvService/Put
grpcurl -plaintext -d '{"key": "/cfg/leader"}'                      localhost:7101 aegis.kv.v1.KvService/Get
grpcurl -plaintext -d '{"key_prefix": "/cfg/"}'                     localhost:7101 aegis.kv.v1.KvService/Watch
```

## Screenshots

Captured live against a running five-node **locks + lease** cluster while the chaos harness injects a
**slow-follower** fault (one follower throttled with `tc netem`) under continuous lock/lease traffic,
plus a **leader partition** that forces a re-election. Every surface below is a read-only consumer of
the telemetry pipeline.

### Operator dashboard — `localhost:4400`

| Live cluster + chaos + telemetry | Telemetry stream + anomaly signals |
|---|---|
| [![dashboard overview](docs/screenshots/01-dashboard-overview.png)](docs/screenshots/01-dashboard-overview.png) | [![telemetry and anomalies](docs/screenshots/06-dashboard-telemetry-anomalies.png)](docs/screenshots/06-dashboard-telemetry-anomalies.png) |
| 5-node topology (leader highlighted, `term`/applied-index per node), the chaos overlay tailing `chaos/events.jsonl`, the SSE telemetry tail, and the anomaly panel. | The live `log_lag_sampled` SSE stream and the derived **critical `slow_follower`** signals firing as the throttled follower's replication lag crosses the threshold. |

### Grafana — AEGIS Overview (`localhost:3000`)

[![grafana overview — all panels](docs/screenshots/02-grafana-overview.png)](docs/screenshots/02-grafana-overview.png)

All seven provisioned panels with live data: **Raft Term** (the 1→2 step is the partition-driven
re-election), **Cluster Role** (one green leader, four blue followers), **Raft Log Lag per Follower**
(the throttled follower spiking ~2k entries behind), **Lease Renewals/sec** and **Lease
Expirations/sec** (driven by a renewed session pool and deliberately-abandoned short-TTL sessions),
**gRPC Request Latency** (p50/p90/p99 over `AcquireLock`/`CreateSession`/`RenewLease`), and **Raft
Commit Index** climbing under load.

| Lease renewals / sec | Lease expirations / sec |
|---|---|
| [![lease renewals](docs/screenshots/07-grafana-lease-renewals.png)](docs/screenshots/07-grafana-lease-renewals.png) | [![lease expirations](docs/screenshots/08-grafana-lease-expirations.png)](docs/screenshots/08-grafana-lease-expirations.png) |
| Per-node session-renewal throughput. | Expirations as the short-TTL sessions lapse. |

| Cluster state (term · role · log-lag) | Prometheus scrape targets |
|---|---|
| [![grafana cluster detail](docs/screenshots/03-grafana-cluster-detail.png)](docs/screenshots/03-grafana-cluster-detail.png) | [![prometheus targets](docs/screenshots/04-prometheus-targets.png)](docs/screenshots/04-prometheus-targets.png) |
| Close-up of the headline panels. | `aegis-locks` job — all five nodes healthy (`localhost:9090`). |

<p align="center">
  <img src="docs/screenshots/05-prometheus-loglag-graph.png" alt="Prometheus expression browser graphing aegis_raft_log_lag over 15 minutes" width="680">
  <br><sub><em>Prometheus expression browser — <code>aegis_raft_log_lag</code> over 15 minutes, showing the chaos-driven lag spike on the throttled follower.</em></sub>
</p>

## Control plane and the LLM

<p align="center">
  <img src="docs/diagrams/control-plane-pipeline.svg" alt="Control-plane pipeline: classifier, proposer, postmortem" width="860">
</p>

The agent is three composable CLIs keyed on a single `Anomaly` JSON contract. The classifier's
*decision* is deterministic heuristics (LangGraph orchestrates the pipeline but does not decide the
anomaly). The proposer is gated by a deterministic safety envelope and is idempotent on the anomaly
evidence. The postmortem drafter renders a deterministic template by default; LLM narration is
opt-in and restricted to four read-only telemetry tools.

The LLM backend is **OpenRouter** by default — one API key, many models:

```bash
cp .env.example .env       # set OPENROUTER_API_KEY and AEGIS_AGENT_MODEL (e.g. a Gemini Flash slug)
```

```bash
# Deterministic, no key required — classify the live cluster and dry-run a config PR:
agents/.venv/bin/python -m aegis_agents.classifier.runner --once \
    --redis-url redis://localhost:6379 \
    --prometheus-url http://localhost:8181/actuator/prometheus \
  | agents/.venv/bin/python -m aegis_agents.proposer.runner --dry-run \
    --config-path aegis-cluster.yml --local-config config-repo/aegis-cluster.yml

# LLM-narrated postmortem via OpenRouter (opt-in):
echo '{"kind":"slow_follower","severity":"critical","evidence":{"follower":"node3","max_lag":650},"suggested_action_class":"raise_heartbeat_interval","observed_at":"2026-06-01T12:00:30Z","window_seconds":60}' \
  | agents/.venv/bin/python -m aegis_agents.postmortem.runner --use-llm --provider openrouter \
    --dry-run --trace-file agents/tests/fixtures/critical_cascade.json
```

The proposer's branch name is `aegis-agent/<kind>/<sha1-of-evidence>`, so re-running the same
anomaly reuses one open PR rather than spamming the queue. The postmortem drafter is idempotent on
issue title.

**Cost.** Every deterministic path (classifier, template postmortem, baseline benchmark) is $0 —
no key, no network. The only metered work is the LLM root-cause path: one call per incident. A
full 33-incident run on `google/gemini-3.1-flash-lite` was **measured at $0.0088** (≈ one cent);
the `./aegis-test.sh` estimate of ~$0.05 is a deliberately conservative upper bound. Cap it further
with `--limit N` / `--sample N`.

## Observability

`aegis-up.sh` brings the stack up with observability by default. To attach it manually:

```bash
docker compose -f docker-compose.kv.yml \
               -f observability/docker-compose.yml \
               -f observability/telemetry.kv.yml up -d --build
docker exec -it aegis-redis redis-cli XREAD BLOCK 0 STREAMS aegis.events '$'   # tail the event stream
```

The `telemetry.{locks,kv}.yml` overlay sets `AEGIS_TELEMETRY_REDIS_URL` on the nodes. It is a
separate overlay because the publisher connects to Redis eagerly at boot — pointing nodes at Redis
while it is absent would fail node startup, so the URL is set only when Redis is up. Metric names
and the full stack are documented in [`observability/README.md`](./observability/README.md).

## Benchmark — ConsensusOps-Bench

A reusable benchmark for coordination-service ops agents, scored on a corpus of **33 labelled Raft
incidents** across two capabilities. The baseline is AEGIS's own deterministic stack, run fully
offline (asserted in `agents/tests/test_benchmark.py`):

| Metric | Deterministic baseline ($0) | LLM-with-retrieval¹ |
|---|---|---|
| Anomaly classification accuracy | **1.000** (33/33) | **1.000** (33/33) |
| Root-cause top-1 accuracy | **0.970** (32/33) | **0.970** (32/33) |
| Root-cause top-3 accuracy | **1.000** (33/33) | **1.000** (33/33) |

> ¹ Live run on `google/gemini-3.1-flash-lite` via OpenRouter (2026-06-01): the LLM-with-retrieval
> root-cause diagnoser **matches the deterministic baseline** on the full corpus — 51 s wall-clock
> for all 33 incidents, **$0.0088** in API spend. The classifier is deterministic in both columns
> (the LLM never classifies). The single top-1 miss (`seed-critical_cascade`, a cascade where an
> election storm masks the disk-bound root cause) is identical in both and is recovered at top-3.

```bash
agents/.venv/bin/python benchmark/run.py                 # deterministic scorecard ($0)
agents/.venv/bin/python benchmark/run.py --json          # machine-readable
# LLM-with-retrieval (measured honestly with a real key):
agents/.venv/bin/python benchmark/run.py --diagnoser rag --provider openrouter \
    --model google/gemini-3.1-flash-lite      # full 33-incident run ≈ $0.01; add --limit N to cap
```

Details and the pluggable agent interface: [`benchmark/README.md`](./benchmark/README.md).

## Local topology

<p align="center">
  <img src="docs/diagrams/run-topology.svg" alt="Local stack topology brought up by aegis-up.sh" width="860">
</p>

## Clients

Both SDKs handle multi-endpoint failover (kill any node, the client rolls over) and renew leases in
a background thread.

```java
try (AegisClient client = AegisClient.builder()
        .lockEndpoints("localhost:7001", "localhost:7002", "localhost:7003")
        .kvEndpoints("localhost:7101", "localhost:7102", "localhost:7103")
        .build()) {
    try (ScopedLock lock = client.locks().acquire("/db/leader")) {
        // critical section; lease auto-renewed by a daemon thread
        System.out.println("fencing token " + lock.fencingToken());
    }
    client.kv().put("/cfg/foo", "bar".getBytes());
}
```

```python
from aegis_client import AegisClient
with AegisClient(lock_endpoints=["localhost:7001"], kv_endpoints=["localhost:7101"]) as client:
    with client.locks.acquire("/db/leader") as lock:
        print("fencing token", lock.fencing_token)
    client.kv.put("/cfg/foo", b"bar")
```

## Testing

```bash
./aegis-test.sh                # interactive: choose offline suites, LLM on/off, benchmark scope
./aegis-test.sh --fast         # agents pytest + benchmark baseline + chaos dry-run (offline, $0)
./aegis-test.sh --all          # adds the Java reactor (mvn -B verify)
```

Server modules ship integration tests that boot a real in-process Ratis cluster; the Java client
tests boot the cluster and the gRPC frontends and drive the SDK end-to-end; the Python client tests
run against an in-memory gRPC fixture. The agents package has a full pytest suite plus the
deterministic benchmark and chaos dry-run smoke.

## Repository layout

```
aegis/
├── aegis.sh                    # interactive launcher (gum TUI)
├── aegis-up.sh / -down.sh      # bring the stack up / down (cluster + observability + dashboard)
├── aegis-test.sh               # interactive test runner (offline | LLM, scope, cost)
├── .env.example                # OpenRouter + Redis + GitHub configuration
├── core/                       # Raft server, base state machine, REST status, RaftMetrics
├── locks-api/ locks/           # lock + lease gRPC service
├── kv-api/    kv/              # versioned KV store with watches
├── telemetry/                  # Redis Streams publisher (Spring auto-config)
├── clients/{java,python}/      # client SDKs
├── observability/              # Prometheus + Grafana + Redis stack and overlays
├── agents/                     # classifier + proposer + postmortem + benchmark (Python)
├── config-repo/                # proposer PR target: versioned aegis-cluster.yml
├── chaos/                      # fault scripts + events.jsonl timeline
├── dashboard/                  # operator dashboard (Express + static UI)
├── benchmark/                  # ConsensusOps-Bench harness
├── website/                    # marketing site (Cloudflare Pages)
├── docs/diagrams/              # the SVG diagrams above
├── docker-compose.yml          # 5-node lock cluster
├── docker-compose.kv.yml       # 5-node KV cluster
├── DESIGN.md                   # ADRs (LLM invariant, Ratis, leader-stamped time, PR-only)
└── spec.md                     # full project spec
```

## License

MIT — see `LICENSE` when added.
