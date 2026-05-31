# AEGIS chaos harness (M9)

Bash scripts that inject controlled faults into a running 5-node cluster
so M6 (classifier) + M7 (proposer) + M8 (postmortem) have something to
react to.

## Prerequisites

1. A running AEGIS cluster:

   ```bash
   docker compose up --build                # lock cluster (locks Dockerfile)
   # — or —
   docker compose -f docker-compose.kv.yml up --build
   ```

2. The cluster image must include `iproute2` + `faketime` + `curl`. The
   M9 Dockerfile tweak in `locks/Dockerfile` and `kv/Dockerfile` adds them.
   If you built images before that change, **rebuild**: `docker compose up --build`.

3. `python3` on the host (used for JSON encoding helpers).

## Scenarios

Every script writes a canonical JSONL event to `chaos/events.jsonl` —
that's the file the M10 dashboard will tail to mark fault timestamps on
the cluster timeline.

| Script | Mechanism | Expected classifier output |
|---|---|---|
| `partition-leader.sh [duration]` | `docker network disconnect` on the leader | `split_brain_risk` during partition; `election_churn` if it persists |
| `slow-follower.sh [delay-ms] [duration] [node]` | `tc qdisc add netem delay` inside the container | `slow_follower` (warning → critical as delay grows) |
| `clock-skew.sh [skew-s] [duration] [node]` | `docker pause/unpause` cycles (proxy for clock drift) | `clock_skew` |
| `kill-and-restore.sh [downtime] [node]` | `docker kill` then `docker start` | `election_churn` or `none` (transient) |
| `flapping-network.sh [period] [cycles] [node]` | repeated `docker network disconnect/connect` | `election_churn` |
| `critical-cascade.sh` | chained slow-follower + leader partition + kill | mixed critical signal — drives the M8 postmortem demo |

## Common environment

```bash
export AEGIS_CLUSTER=locks         # or "kv"
export AEGIS_NETWORK=aegis_default # docker-compose default network name
export AEGIS_NODE_IFACE=eth0       # container-side interface
export CHAOS_DRY_RUN=1             # print what each script would do and exit 0
```

`CHAOS_DRY_RUN` is the recommended first invocation when you're testing
the harness against a new compose stack — it logs the intended docker
commands without actually touching the containers.

## Quick walkthrough

```bash
# Bring up the cluster:
docker compose up --build -d

# Sanity-check the harness:
CHAOS_DRY_RUN=1 chaos/partition-leader.sh
CHAOS_DRY_RUN=1 chaos/slow-follower.sh
# … etc.

# Run for real:
chaos/slow-follower.sh 500 60          # 500ms delay for 60 seconds

# In another terminal, tail the agent:
( cd agents && . .venv/bin/activate && \
    aegis-classifier --redis-url redis://localhost:6379 \
                    --prometheus-url http://localhost:8081/actuator/prometheus \
                    --window-seconds 30 )

# Pipe a single window into the proposer (dry-run):
aegis-classifier --once \
    --redis-url redis://localhost:6379 \
    --prometheus-url http://localhost:8081/actuator/prometheus \
  | aegis-proposer --dry-run --config-path aegis-cluster.yml \
    --local-config config-repo/aegis-cluster.yml

# After a critical-cascade, draft the postmortem:
chaos/critical-cascade.sh
aegis-classifier --once \
    --redis-url redis://localhost:6379 \
    --prometheus-url http://localhost:8081/actuator/prometheus \
  | aegis-postmortem --dry-run
```

## Output format

`chaos/events.jsonl` is one JSON object per line. Schema:

```json
{"at": "2026-05-26T12:00:30Z",
 "cluster": "locks",
 "phase": "start" | "end",
 "scenario": "partition-leader" | "slow-follower" | ...,
 "args": {<scenario-specific>} | null,
 "result": "ok" | "dry_run" | <error string>}
```

The M10 dashboard correlates `at` against the Redis Streams event log to
mark injected events on the cluster timeline.

## Mechanism notes — what we did *not* use

The spec calls for Toxiproxy. We use `tc qdisc netem` + `docker network`
+ `docker pause` instead. Two reasons:

1. **Operational simplicity.** Toxiproxy would require inserting a proxy
   container between every pair of Raft peers in the compose stack (5×4
   = 20 proxies for a 5-node cluster). That's a non-trivial compose
   rewrite. `tc` runs *inside* the existing container.
2. **One-knob-per-scenario.** The chaos scripts are deliberately narrow:
   each scenario maps to one fault. `tc` gives finer per-direction
   control than disconnect+connect does, but our scripts only need the
   coarse signal.

If you later want true per-flow chaos (e.g. drop X% of packets from node1
to node3 but not node1 to node2), swap any individual script over to a
Toxiproxy-backed implementation. The script interface
(`scenario_start`/`scenario_end` event format) is what M10 reads, not
the implementation underneath.
