# ConsensusOps-Bench

**A reusable benchmark for coordination-service ops agents.**

ConsensusOps-Bench scores an operations agent for a Raft-based distributed
coordination service (locks / leases / config — Chubby/etcd/ZooKeeper class) on
two distinct, separately-reported capabilities, using a labelled corpus of
incident telemetry:

1. **Anomaly classification accuracy** — given an incident's telemetry window,
   does the agent fire the right anomaly *kind* (`slow_follower`,
   `split_brain_risk`, `clock_skew`, `election_churn`, `lease_starvation`,
   `none`)? Scored against each incident's `classifier_label`.
2. **Root-cause accuracy** — does the agent's diagnoser rank the right *root
   cause* (`slow_follower_disk`, `network_partition`, `clock_drift`,
   `election_storm`, `lease_starvation`, `healthy`) at **top-1**, and within
   **top-k**? Scored against each incident's `root_cause` ground truth.

The two are deliberately separate: a classifier answers *"what signal fired?"*
and a diagnoser answers *"what actually caused it?"*. One classifier kind can
map to several root causes (a lagging follower may be a slow disk, a saturated
link, or a partition) and one root cause can light up several signals — so the
corpus labels both, independently.

It is the reusable byproduct of AEGIS's RAG root-cause diagnoser work: the
labelled incident corpus *is* the benchmark dataset, at near-zero marginal cost.

## Dataset

The corpus lives at [`agents/incidents/`](../agents/incidents/) — **33 labelled
incidents** as self-contained JSON files, generated deterministically (no RNG)
from 7 hand-authored seed fixtures plus 26 parameterised synthetic variants.
See [`agents/incidents/README.md`](../agents/incidents/README.md) for the full
schema and the regeneration command.

Each file:

```jsonc
{
  "id":            "slow_follower_disk-0003",   // unique, stable id
  "root_cause":    "slow_follower_disk",        // ground-truth root cause (one of 6)
  "classifier_label": "slow_follower",          // ground-truth anomaly kind (one of 6)
  "severity":      "warning",                   // "info" | "warning" | "critical"
  "synthetic":     true,                         // generated vs. hand-authored seed
  "notes":         "single follower node2 disk-bound, lag=380",
  "observed_at":   "2026-06-01T09:03:00Z",       // ISO-8601 UTC
  "window_seconds": 30,
  "events":  [ /* chaos/replay trace shape */ ],
  "metrics": [ /* chaos/replay trace shape */ ]
}
```

The `events` / `metrics` arrays are byte-compatible with AEGIS's chaos traces
and the classifier replay format, so an entry can be replayed through a classifier *and*
drafted into a postmortem with no translation.

**Label sets** (6 each):

| Anomaly kind (`classifier_label`) | Root cause (`root_cause`) | Count by root cause |
|---|---|---|
| `slow_follower` | `slow_follower_disk` | 8 |
| `split_brain_risk` | `network_partition` | 5 |
| `clock_skew` | `clock_drift` | 5 |
| `election_churn` | `election_storm` | 5 |
| `lease_starvation` | `lease_starvation` | 5 |
| `none` | `healthy` | 5 |

**Size:** 33 incidents (7 seed + 26 synthetic), every root cause covered.

## How to run

```bash
cd agents
.venv/bin/python -m aegis_agents.benchmark            # human-readable scorecard
.venv/bin/python -m aegis_agents.benchmark --json     # machine-readable scorecard
.venv/bin/python -m aegis_agents.benchmark --k 5      # change the top-k cutoff
.venv/bin/python -m aegis_agents.benchmark --corpus-dir /path/to/your/incidents
```

A thin convenience wrapper is also provided at the repo root:

```bash
python benchmark/run.py            # equivalent to the module invocation above
python benchmark/run.py --json
```

## How to plug in your own agent

ConsensusOps-Bench scores **your** agent's components, not just AEGIS's. Both
scored pieces are swappable:

- **classifier** — any `Callable[[TelemetryWindow], Anomaly]`. Only the emitted
  `Anomaly.kind` is scored, against each incident's `classifier_label`.
- **diagnoser** — any object with a
  `diagnose(*, anomaly, window, source) -> DiagnosisResult` method (the
  `Diagnoser` protocol). Root-cause scoring reuses the diagnoser's `evaluate`.

```python
from aegis_agents.benchmark import run_benchmark
from aegis_agents.postmortem.corpus import load_corpus
from aegis_agents.postmortem.diagnosis import DiagnosisResult, Hypothesis

# --- your diagnoser: rank candidate root causes from the telemetry window ---
class MyDiagnoser:
    def diagnose(self, *, anomaly, window, source) -> DiagnosisResult:
        # ... your logic here; return a ranked list of Hypotheses ...
        return DiagnosisResult(
            hypotheses=[Hypothesis(cause="network_partition", confidence=0.7,
                                   evidence=["my evidence"])],
            similar_incident=None,
            strategy="my_agent_v1",
        )

# --- your classifier: map a telemetry window to an Anomaly kind --------------
def my_classifier(window):
    from aegis_agents.common.anomaly import Anomaly
    # ... your logic here; return an Anomaly whose .kind is scored ...
    return Anomaly.healthy(observed_at=window.ended_at,
                           window_seconds=window.duration_seconds or 30.0)

corpus = load_corpus()
card = run_benchmark(corpus, classifier=my_classifier, diagnoser=MyDiagnoser(), k=3)
print(card.format_text())          # or: card.to_dict() for JSON
```

Pass either, both, or neither — omitting a component falls back to the AEGIS
deterministic baseline for that capability.

## Results

### Baseline scorecard (AEGIS deterministic stack)

The built-in baseline is AEGIS's own deterministic stack — the
`ClassifierGraph` for classification and the `HeuristicDiagnoser` for
root-cause — both run **fully offline** (no API key, no network), so these are
real, reproducible numbers, asserted in `agents/tests/test_benchmark.py`.

```
================================================================
ConsensusOps-Bench — scorecard
================================================================
corpus            : 33 labelled incidents
diagnoser strategy: heuristic

[1] Anomaly classification (kind vs classifier_label)
    accuracy : 1.000 (33/33)
    per-class:
      clock_skew         5/5
      election_churn     5/5
      lease_starvation   5/5
      none               5/5
      slow_follower      8/8
      split_brain_risk   5/5
    misses   : none

[2] Root-cause accuracy (root_cause vs ground truth)
    top-1    : 0.970 (32/33)
    top-3    : 1.000 (33/33)
    per-cause top-1:
      clock_drift        5/5
      election_storm     5/5
      healthy            5/5
      lease_starvation   5/5
      network_partition  5/5
      slow_follower_disk 7/8
    misses (honest):
      seed-critical_cascade: gt=slow_follower_disk top1=election_storm top3=[election_storm, network_partition, slow_follower_disk]
================================================================
```

| Metric | Baseline |
|---|---|
| Anomaly classification accuracy | **1.000** (33/33) |
| Root-cause top-1 accuracy | **0.970** (32/33) |
| Root-cause top-3 accuracy | **1.000** (33/33) |

The single root-cause top-1 miss (`seed-critical_cascade`, a multi-failure
incident where the election storm dominates the lag signal) is reported
honestly and is recovered at top-3. Regenerate these numbers any time with the
run command above.

### LLM-augmented numbers — coming soon

AEGIS also ships a `RetrievalAugmentedDiagnoser` (LLM-with-retrieval). Its
accuracy **delta over the baseline** is measured by running the harness
*manually* with a real `ANTHROPIC_API_KEY` — it is **not** reported here yet and
is **not** fabricated. The table above is exactly what the deterministic harness
computes today. Without a key the LLM path degrades to the heuristic baseline,
which is the honest signal that no LLM actually ran. LLM-augmented numbers will
be added here once measured.

## What's measured vs. forthcoming (honesty)

- **Measured now (deterministic, in CI):** anomaly classification accuracy and
  heuristic root-cause top-1/top-k on the 33-incident labelled corpus. The
  numbers above are reproduced by `agents/tests/test_benchmark.py`.
- **Forthcoming (not fabricated):** LLM-with-retrieval root-cause accuracy,
  measured manually with a real API key; and broader corpus coverage (more
  hand-authored real-incident traces beyond the synthetic variants).
