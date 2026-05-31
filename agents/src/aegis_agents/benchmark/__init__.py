"""ConsensusOps-Bench — a reusable benchmark for coordination-service ops agents.

ConsensusOps-Bench reuses the labelled incident corpus that powers the
retrieval-augmented root-cause diagnoser. It scores two distinct capabilities
of an ops agent for a Raft-based coordination service, on the *same* labelled
corpus (``agents/incidents/``):

1. **Anomaly classification accuracy** — does the agent's classifier fire the
   right anomaly *kind* (``slow_follower`` / ``split_brain_risk`` / …) for each
   incident? Scored against each incident's ``classifier_label``.
2. **Root-cause accuracy** — does the agent's diagnoser put the right *root
   cause* (``slow_follower_disk`` / ``network_partition`` / …) at top-1, and
   within top-k? Scored against each incident's ``root_cause`` ground truth,
   reusing :func:`~aegis_agents.postmortem.eval_diagnosis.evaluate`.

The built-in baseline is AEGIS's own deterministic stack: the
:class:`~aegis_agents.classifier.graph.ClassifierGraph` for classification and
the :class:`~aegis_agents.postmortem.diagnosis.HeuristicDiagnoser` for
root-cause. Both run fully offline (no API key, no network), so the printed
scorecard is a real, reproducible number — not a fabricated LLM claim.

**Pluggable.** A third party evaluates *their own* agent by passing a callable
classifier and/or a :class:`~aegis_agents.postmortem.diagnosis.Diagnoser` to
:func:`run_benchmark`. See :mod:`aegis_agents.benchmark.runner` for the
interface.
"""

from .runner import (
    BenchmarkScorecard,
    ClassificationReport,
    Classifier,
    baseline_classifier,
    default_diagnoser,
    run_benchmark,
    score_classification,
)

__all__ = [
    "BenchmarkScorecard",
    "ClassificationReport",
    "Classifier",
    "baseline_classifier",
    "default_diagnoser",
    "run_benchmark",
    "score_classification",
]
