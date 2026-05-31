# AEGIS

> **Self-Healing Distributed Coordination Service.** Raft-grade locks, leases, and config with an LLM in the control plane — never the data plane — observing, recommending, and writing the postmortems.

This repository tracks AEGIS as it grows from a Raft service into the full agentic-ops platform described in [spec.md](./spec.md). Modules ship one at a time; the data-plane invariant — **the LLM never sits in the request path** — is enforced by construction.

## Status

| Module | Status | Notes |
|---|---|---|
| **M1 — Raft Core Service** | Done | Apache Ratis + Spring Boot; leader election + failover under integration test |
| **M2 — Lock + Lease API** | Done | Chubby-style sessions + locks over Raft; linearizability tested with concurrent contenders |
| **M3 — Configuration Store** | Done | K-V over Raft with per-key version history, prefix range, watches on every replica |
| **M4 — Client Libraries** | Done | Java + Python SDKs with scoped locks, auto-renewing leases, multi-endpoint failover, watch streams |
| **M5 — Telemetry Pipeline** | Done | Prometheus metrics + Redis Streams events + provisioned Grafana dashboard |
| **M6 — Anomaly Classifier** | Done | LangGraph + heuristic rules over the M5 feed; 7/7 accurate on canned trace fixtures |
| **M7 — Config Proposer** | Done | YAML patches against `config-repo/` opened as GitHub PRs (PyGithub) + dry-run mode |
| **M8 — Postmortem Drafter** | Done | Tool-using agent (template + optional Claude SDK strategies) → GitHub Issues |
| **M9 — Chaos Harness** | Done | 5 scenario scripts + critical cascade, `chaos/events.jsonl` canonical event log |
| **M10 — Cluster Dashboard** | Done | Express proxy + single-page Tailwind UI; live topology, SSE telemetry, chaos overlay |

**🌐 Marketing website live:** [https://aegis-controlplane-website.pages.dev](https://aegis-controlplane-website.pages.dev) (Cloudflare Pages)

## Quickstart

```bash
# 1. Build and test everything
mvn -B verify

# 2. Run a 5-node lock cluster locally via Docker
docker compose up --build

# 3. Or a 5-node K-V (configuration store) cluster
docker compose -f docker-compose.kv.yml up --build
```

After `docker compose up`, the **lock** cluster exposes:

| Node | HTTP (status + actuator) | gRPC (LockService) | Ratis (cluster-internal) |
|---|---|---|---|
| node1 | `http://localhost:8081` | `localhost:7001` | 9001 |
| node2 | `http://localhost:8082` | `localhost:7002` | 9001 |
| node3 | `http://localhost:8083` | `localhost:7003` | 9001 |
| node4 | `http://localhost:8084` | `localhost:7004` | 9001 |
| node5 | `http://localhost:8085` | `localhost:7005` | 9001 |

The **K-V** cluster (separate compose file) exposes HTTP `8181..8185` and gRPC `7101..7105`.

### Inspect cluster state

```bash
curl -s http://localhost:8081/cluster/status | jq
curl -s http://localhost:8081/cluster/peers  | jq
curl -s http://localhost:8081/cluster/leader | jq
```

### Talk to LockService with `grpcurl`

```bash
# create a session
grpcurl -plaintext -d '{"ttl_ms": 15000}' localhost:7001 aegis.locks.v1.LockService/CreateSession

# acquire a lock (substitute the session id)
grpcurl -plaintext -d '{"name": "/db/leader", "session_id": "<SESSION_ID>"}' \
    localhost:7001 aegis.locks.v1.LockService/AcquireLock
```

### Talk to KvService with `grpcurl`

```bash
# write a value
grpcurl -plaintext -d '{"key": "/cluster/leader", "value": "bm9kZTE="}' \
    localhost:7101 aegis.kv.v1.KvService/Put

# read it back (linearizable read via Raft)
grpcurl -plaintext -d '{"key": "/cluster/leader"}' \
    localhost:7101 aegis.kv.v1.KvService/Get

# stream events under a prefix (watch survives leader failover — events flow on
# every replica)
grpcurl -plaintext -d '{"key_prefix": "/cluster/"}' \
    localhost:7101 aegis.kv.v1.KvService/Watch
```

## Architecture (current modules)

```
                        ┌──────────────────────────────┐
   gRPC clients ─────►  │  LockService   │  KvService   │  (M2, M3)
                        │  sessions+locks│  K-V+watches │
                        └────────┬───────┴──────┬───────┘
                                 │              │
                                 ▼              ▼
                        ┌──────────────┐ ┌──────────────┐
                        │ LockState    │ │ KvState      │
                        │ Machine      │ │ Machine      │
                        │ (M2)         │ │ (M3)         │
                        └──────┬───────┘ └──────┬───────┘
                               │                │
                               └────────┬───────┘
                                        ▼
                        ┌──────────────────────────────┐
                        │  Apache Ratis Raft cluster    │  (M1)
                        │  5 nodes, on-disk log/snapshot│
                        └──────────────────────────────┘
```

The lock state machine carries **leader-stamped wall-clock time** on every log entry so that TTL math is reproducible across replicas. The data plane has no LLM, no Python, no agent — that lives in the (not-yet-built) control-plane sidecar.

## Repository layout

```
aegis/
├── pom.xml                              # parent (Java 25, Spring Boot 3.5, Ratis 3.1)
├── core/                                # M1: Raft server, base state machine, REST status, M5 RaftMetrics
├── locks-api/                           # M4: locks.proto + generated stubs (client-safe)
├── locks/                               # M2: LockStateMachine, gRPC server, Lease ticker
├── kv-api/                              # M4: kv.proto + generated stubs (client-safe)
├── kv/                                  # M3: KvStateMachine, gRPC server
├── telemetry/                           # M5: Redis Streams publisher (auto-config)
├── clients/
│   ├── java/                            # M4: AegisClient + LockClient + KvClient (Java)
│   └── python/                          # M4: aegis_client (Python)
├── observability/                       # M5: Prometheus + Grafana + Redis compose, dashboards
├── agents/                              # M6 classifier + M7 proposer + M8 postmortem (Python)
├── config-repo/                         # M7 PR target: versioned aegis-cluster.yml
├── chaos/                               # M9 chaos scripts + events.jsonl canonical log
├── dashboard/                           # M10 operator dashboard (Express + Tailwind static UI)
├── website/                             # Marketing site (Cloudflare Pages)
├── DESIGN.md                            # Core ADRs (LLM invariant, Ratis, leader-stamped time, PR-only)
├── .github/workflows/ci.yml             # Java + Python + chaos CI
├── docker-compose.yml                   # 5-node lock cluster
├── docker-compose.kv.yml                # 5-node K-V cluster (sibling)
└── spec.md                              # the full project spec
```

## Observability

```bash
# Bring up Prometheus + Grafana + Redis alongside the lock cluster
docker compose -f docker-compose.yml -f observability/docker-compose.yml up --build
```

Then open:
- **Grafana** — http://localhost:3000 (admin / admin) — `AEGIS Overview` dashboard pre-loaded.
- **Prometheus** — http://localhost:9090 — each node's `/actuator/prometheus` is scraped every 5s.

Enable Redis Streams event publishing on the AEGIS nodes by setting `AEGIS_TELEMETRY_REDIS_URL=redis://aegis-redis:6379`. Then tail the stream:

```bash
docker exec -it aegis-redis redis-cli XREAD BLOCK 0 STREAMS aegis.events '$'
```

Metric names + the full stack details are in [observability/README.md](observability/README.md).

## Control-plane agents (M6 + M7 + M8)

All three agents live in [`agents/`](agents/) — Python sidecar that consumes the M5 telemetry surface. **The LLM never sits in the data path.** The classifier's decision layer is deterministic heuristics; LangGraph orchestrates the pipeline but doesn't decide anomaly types. The postmortem drafter's default strategy is also deterministic (a template); the Claude Agent SDK is an opt-in `--use-claude` flag.

```bash
cd agents
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                  # 99 tests; 7/7 fixture traces classify correctly; chaos dry-runs smoke green

# Dry-run the whole pipeline (no GitHub call):
echo '{"kind":"slow_follower","severity":"warning","evidence":{"follower":"node3","max_lag":420},"suggested_action_class":"raise_heartbeat_interval","observed_at":"2026-05-26T12:00:00Z","window_seconds":30}' \
  | aegis-proposer --dry-run --config-path aegis-cluster.yml --local-config ../config-repo/aegis-cluster.yml

# Draft a postmortem against a canned cascade trace (deterministic template):
echo '{"kind":"slow_follower","severity":"critical","evidence":{"follower":"node3","max_lag":650},"suggested_action_class":"raise_heartbeat_interval","observed_at":"2026-05-26T12:00:30Z","window_seconds":60}' \
  | aegis-postmortem --dry-run --trace-file tests/fixtures/critical_cascade.json

# Live: emit one Anomaly per tick from the running cluster + open a real PR:
aegis-classifier --once \
    --redis-url redis://localhost:6379 \
    --prometheus-url http://localhost:8081/actuator/prometheus \
  | aegis-proposer \
    --github-token "$GITHUB_TOKEN" \
    --config-repo your-org/aegis-config \
    --config-path aegis-cluster.yml

# Same live pipe but file a GitHub Issue with a postmortem (use --use-claude for the SDK strategy):
aegis-classifier --once \
    --redis-url redis://localhost:6379 \
    --prometheus-url http://localhost:8081/actuator/prometheus \
  | aegis-postmortem \
    --redis-url redis://localhost:6379 \
    --issues-repo your-org/aegis-incidents \
    --github-token "$GITHUB_TOKEN"
```

The proposer is idempotent — re-running the same Anomaly produces the same branch name (`aegis-agent/<kind>/<sha1-of-evidence>`) and reuses an existing open PR. The postmortem drafter is similarly idempotent on issue title. See [`agents/README.md`](agents/README.md) for the full Anomaly schema and tuning policy notes.

## Chaos harness (M9)

Bash scripts that inject controlled faults into a running cluster so the agents have something to react to:

```bash
make locks-up              # bring up the cluster (rebuilds with iproute2 + faketime)
make chaos-dry             # smoke-test every script with CHAOS_DRY_RUN=1 (no containers touched)
make chaos-slow            # 500ms tc-netem delay on a follower for 60s
make chaos-partition       # docker network disconnect on the leader
make chaos-cascade         # multi-fault chain that drives the M8 postmortem demo
tail -f chaos/events.jsonl # canonical injected-event timeline
```

Full scenario list and the design note on *why we chose `tc` + `docker network` over Toxiproxy* live in [`chaos/README.md`](chaos/README.md).

## Operator dashboard (M10)

```bash
make locks-up                                       # 5-node cluster
make observability-up                               # Prometheus + Grafana + Redis (M5 feed)
cd dashboard && npm install && npm start            # http://localhost:4400
```

The dashboard is a single page (Tailwind via CDN) backed by a tiny Express proxy. It shows live cluster topology with the leader highlighted, a Server-Sent-Events tail of the Redis Streams telemetry feed, browser-side anomaly signalling derived from the stream, and an overlay of M9 chaos events from `chaos/events.jsonl`. Read-only consumer of the data plane — mutations stay on M7's PR queue and M8's Issue queue. See [`dashboard/README.md`](dashboard/README.md).

## Talk to the cluster from your code

### Java

```xml
<dependency>
  <groupId>io.aegis</groupId>
  <artifactId>aegis-client-java</artifactId>
  <version>0.1.0-SNAPSHOT</version>
</dependency>
```

```java
try (AegisClient client = AegisClient.builder()
        .lockEndpoints("localhost:7001", "localhost:7002", "localhost:7003")
        .kvEndpoints("localhost:7101", "localhost:7102", "localhost:7103")
        .build()) {

    try (ScopedLock lock = client.locks().acquire("/db/leader")) {
        // critical section; lease auto-renewed by a daemon thread
        System.out.println("Acquired with fencing token " + lock.fencingToken());
    }

    client.kv().put("/cfg/foo", "bar".getBytes());
    var entry = client.kv().get("/cfg/foo").orElseThrow();
}
```

### Python

```bash
pip install -e clients/python
cd clients/python && make protos
```

```python
from aegis_client import AegisClient

with AegisClient(lock_endpoints=["localhost:7001", "localhost:7002"],
                 kv_endpoints=["localhost:7101", "localhost:7102"]) as client:
    with client.locks.acquire("/db/leader") as lock:
        print(f"acquired with fencing token {lock.fencing_token}")

    client.kv.put("/cfg/foo", b"bar")
    print(client.kv.get("/cfg/foo").value)
```

Both clients handle multi-endpoint failover (kill any one node, client transparently rolls over) and automatic lease renewal in a background thread.

## Tests and coverage

```bash
# Java (all modules)
mvn -B verify
open clients/java/target/site/jacoco/index.html

# Python client
cd clients/python && pytest -q
```

Every server module ships integration tests that boot a real 3-node Ratis cluster in-process. The Java client tests boot the cluster *and* the gRPC frontends, then drive the SDK end-to-end. The Python tests run against an in-memory gRPC fixture (server replication is covered by the Java integration tests).

## License

MIT — see `LICENSE` when added.
