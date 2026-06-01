# AEGIS labelled incident corpus (ConsensusOps-Bench seed)

This directory is the **labelled incident corpus** for the RAG root-cause
diagnoser's retrieval-augmented root-cause diagnosis evaluation. It is also the seed for
the reusable **ConsensusOps-Bench** benchmark (a later step packages it; this
corpus is kept clean and reusable so that packaging is near-zero cost).

Each `*.json` file is one incident, annotated with a **ground-truth root-cause
label** that the diagnoser is scored against.

## Regenerating

The corpus is generated deterministically (no RNG) from the 7 hand-authored
seed fixtures in `agents/tests/fixtures/` plus parameterised synthetic
variants. Re-running overwrites with byte-identical output:

```bash
cd agents
.venv/bin/python -m aegis_agents.postmortem.corpus
```

## Root-cause taxonomy

The diagnoser ranks over six ground-truth root causes. These are distinct from
the classifier *anomaly kinds*: the classifier answers "what signal fired?",
the diagnoser answers "what actually caused it?". A classifier kind can map to
several root causes and vice versa (see `postmortem/corpus.py`).

| `root_cause` | meaning | typical classifier kind |
|---|---|---|
| `slow_follower_disk` | one follower's append pipeline can't keep up (disk/IO/GC on that host); sustained single-follower lag, no leadership churn | `slow_follower` |
| `network_partition` | link/node isolation: concurrent leaders, partition-heal signatures, or lag co-occurring with leader changes | `split_brain_risk` |
| `clock_drift` | a node's wall clock diverged (NTP/chrony broke); cross-node timestamp spread / future-stamped events | `clock_skew` |
| `election_storm` | rapid repeated term changes; no node holds leadership long enough to commit | `election_churn` |
| `lease_starvation` | lease expirations spike vs renewals (tick-scheduler starvation / congested renew path) | `lease_starvation` |
| `healthy` | no anomaly; baseline operation | `none` |

## Schema (one JSON object per file)

```jsonc
{
  "id":            "slow_follower_disk-0003",   // unique, stable id
  "root_cause":    "slow_follower_disk",        // ground-truth label (REQUIRED, one of the six above)
  "classifier_label": "slow_follower",          // the classifier kind expected to fire (informational)
  "severity":      "warning",                   // "info" | "warning" | "critical"
  "synthetic":     true,                         // generated variant vs. hand-authored seed
  "notes":         "single follower node2 disk-bound, lag=380",
  "observed_at":   "2026-06-01T09:03:00Z",       // ISO-8601 UTC
  "window_seconds": 30,
  "events":  [ { "type": "...", "node": "...", "at": "...", ... } ],   // chaos/replay trace shape
  "metrics": [ { "name": "...", "labels": { ... }, "value": 0.0 } ]    // chaos/replay trace shape
}
```

The `events` / `metrics` arrays are byte-compatible with the chaos traces
and `aegis_agents.classifier.replay.Trace`, so any entry can be replayed
through the classifier *and* drafted into a postmortem with no translation.

## Loading + scoring

```python
from aegis_agents.postmortem.corpus import load_corpus
from aegis_agents.postmortem.diagnosis import HeuristicDiagnoser
from aegis_agents.postmortem.eval_diagnosis import evaluate

corpus = load_corpus()                       # validates every entry is labelled
report = evaluate(HeuristicDiagnoser(), corpus, k=3)
print(report.top1_accuracy, report.topk_accuracy)
```

Or via the harness CLI:

```bash
.venv/bin/python -m aegis_agents.postmortem.eval_diagnosis            # baseline (offline)
.venv/bin/python -m aegis_agents.postmortem.eval_diagnosis --diagnoser rag   # LLM path (needs a key)
```

## Honesty note on evaluation

The deterministic `HeuristicDiagnoser` baseline runs fully offline and its
accuracy is asserted in CI (`tests/test_eval_diagnosis.py`). The LLM accuracy
delta from `RetrievalAugmentedDiagnoser` is measured by running the harness
**manually with a real `ANTHROPIC_API_KEY`** — CI does not assert a fabricated
"LLM beats baseline" number. Without a key the RAG path degrades to the
baseline (strategy tagged `retrieval_augmented(fallback=heuristic)`), which is
the honest signal that no LLM actually ran.
