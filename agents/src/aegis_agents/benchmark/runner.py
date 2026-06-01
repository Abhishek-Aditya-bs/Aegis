"""ConsensusOps-Bench runner — load the labelled corpus, score two
capabilities, print (or emit JSON for) a clean scorecard.

Run the built-in baseline (AEGIS's own deterministic classifier + heuristic
diagnoser) over ``agents/incidents/``::

    cd agents && .venv/bin/python -m aegis_agents.benchmark
    cd agents && .venv/bin/python -m aegis_agents.benchmark --json

Pluggable interface
-------------------
Both scored components are swappable so a third party can benchmark *their
own* agent against the same labelled corpus:

- **classifier** — any ``Callable[[TelemetryWindow], Anomaly]``. The built-in
  baseline is :func:`baseline_classifier` (the
  :class:`~aegis_agents.classifier.graph.ClassifierGraph`). Only the emitted
  ``Anomaly.kind`` is scored, against each incident's ``classifier_label``.
- **diagnoser** — any object satisfying the
  :class:`~aegis_agents.postmortem.diagnosis.Diagnoser` protocol (a
  ``diagnose(*, anomaly, window, source) -> DiagnosisResult``). The built-in
  baseline is :class:`~aegis_agents.postmortem.diagnosis.HeuristicDiagnoser`.
  Root-cause scoring reuses
  :func:`~aegis_agents.postmortem.eval_diagnosis.evaluate`.

Example — score your own diagnoser::

    from aegis_agents.benchmark import run_benchmark
    from aegis_agents.postmortem.corpus import load_corpus

    class MyDiagnoser:
        def diagnose(self, *, anomaly, window, source):
            ...  # return a DiagnosisResult with ranked Hypotheses

    card = run_benchmark(load_corpus(), diagnoser=MyDiagnoser(), k=3)
    print(card.format_text())

The classifier scoring is independent of the diagnoser scoring; pass either,
both, or neither (neither => the full AEGIS baseline).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..common.anomaly import Anomaly
from ..common.telemetry import TelemetryWindow
from ..classifier.graph import ClassifierGraph
from ..postmortem.corpus import IncidentRecord, load_corpus
from ..postmortem.diagnosis import (
    Diagnoser,
    HeuristicDiagnoser,
    window_from_incident,
)
from ..postmortem.eval_diagnosis import EvalReport, evaluate

# A classifier is anything that maps a telemetry window to an Anomaly.
Classifier = Callable[[TelemetryWindow], Anomaly]


def baseline_classifier() -> Classifier:
    """The built-in AEGIS anomaly classifier as a plain callable.

    No LLM in this path — it's the deterministic LangGraph rule pipeline.
    Constructed once and reused across the corpus.
    """
    graph = ClassifierGraph()
    return graph.classify


def default_diagnoser() -> Diagnoser:
    """The built-in AEGIS heuristic root-cause diagnoser (the baseline)."""
    return HeuristicDiagnoser()


# --------------------------------------------------------------------------- #
# Capability 1: anomaly classification accuracy                               #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ClassificationScore:
    """One incident's classification outcome."""

    incident_id: str
    ground_truth: str  # the incident's classifier_label
    predicted: str  # the emitted Anomaly.kind
    correct: bool


@dataclass
class ClassificationReport:
    """Anomaly-classification accuracy + a per-class confusion summary."""

    scores: list[ClassificationScore] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.scores)

    @property
    def correct(self) -> int:
        return sum(1 for s in self.scores if s.correct)

    @property
    def accuracy(self) -> float:
        return self.correct / self.n if self.n else 0.0

    def per_class(self) -> dict[str, dict[str, int]]:
        """Per-ground-truth-label breakdown: ``{label: {correct, total}}``."""
        out: dict[str, dict[str, int]] = {}
        for s in self.scores:
            bucket = out.setdefault(s.ground_truth, {"correct": 0, "total": 0})
            bucket["total"] += 1
            if s.correct:
                bucket["correct"] += 1
        return out

    def confusion(self) -> dict[str, dict[str, int]]:
        """Confusion summary: ``{ground_truth: {predicted: count}}``.

        Only off-diagonal (mis-predicted) cells plus correct counts are kept;
        a fully-correct class maps to ``{label: {label: total}}``.
        """
        out: dict[str, dict[str, int]] = {}
        for s in self.scores:
            row = out.setdefault(s.ground_truth, {})
            row[s.predicted] = row.get(s.predicted, 0) + 1
        return out

    def misses(self) -> list[ClassificationScore]:
        return [s for s in self.scores if not s.correct]

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "accuracy": round(self.accuracy, 4),
            "correct": self.correct,
            "per_class": self.per_class(),
            "confusion": self.confusion(),
            "misses": [
                {"id": m.incident_id, "ground_truth": m.ground_truth,
                 "predicted": m.predicted}
                for m in self.misses()
            ],
        }


def score_classification(
    classifier: Classifier, corpus: list[IncidentRecord]
) -> ClassificationReport:
    """Run ``classifier`` over every incident; score the emitted ``kind``
    against the incident's ``classifier_label``.

    The window is built with the same projection the root-cause eval uses
    (:func:`window_from_incident`), so the classifier sees exactly the
    telemetry the diagnoser sees — and the same telemetry the live classifier
    path would consume.
    """
    report = ClassificationReport()
    for record in corpus:
        window = window_from_incident(record)
        anomaly = classifier(window)
        predicted = anomaly.kind
        report.scores.append(ClassificationScore(
            incident_id=record.id,
            ground_truth=record.classifier_label,
            predicted=predicted,
            correct=(predicted == record.classifier_label),
        ))
    return report


# --------------------------------------------------------------------------- #
# Combined scorecard                                                          #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class BenchmarkScorecard:
    """The full ConsensusOps-Bench result over one corpus run."""

    n: int
    k: int
    classification: ClassificationReport
    root_cause: EvalReport
    corpus_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "benchmark": "ConsensusOps-Bench",
            "corpus_dir": self.corpus_dir,
            "n_incidents": self.n,
            "k": self.k,
            "classification": self.classification.to_dict(),
            "root_cause": self.root_cause.to_dict(),
        }

    def format_text(self) -> str:
        c = self.classification
        rc = self.root_cause
        lines: list[str] = []
        lines.append("=" * 64)
        lines.append("ConsensusOps-Bench — scorecard")
        lines.append("=" * 64)
        lines.append(f"corpus            : {self.n} labelled incidents"
                     + (f"  ({self.corpus_dir})" if self.corpus_dir else ""))
        rc_strategies = ", ".join(sorted({s.strategy for s in rc.scores})) or "-"
        lines.append(f"diagnoser strategy: {rc_strategies}")
        lines.append("")
        lines.append("[1] Anomaly classification (kind vs classifier_label)")
        lines.append(f"    accuracy : {c.accuracy:.3f} ({c.correct}/{c.n})")
        lines.append("    per-class:")
        for label, b in sorted(c.per_class().items()):
            lines.append(f"      {label:18s} {b['correct']}/{b['total']}")
        if c.misses():
            lines.append("    misses (honest):")
            for m in c.misses():
                lines.append(f"      {m.incident_id}: "
                             f"gt={m.ground_truth} predicted={m.predicted}")
        else:
            lines.append("    misses   : none")
        lines.append("")
        lines.append("[2] Root-cause accuracy (root_cause vs ground truth)")
        lines.append(f"    top-1    : {rc.top1_accuracy:.3f} "
                     f"({rc.top1_correct}/{rc.n})")
        lines.append(f"    top-{self.k}    : {rc.topk_accuracy:.3f} "
                     f"({rc.topk_correct}/{rc.n})")
        lines.append("    per-cause top-1:")
        for cause, b in sorted(rc.per_cause_top1().items()):
            lines.append(f"      {cause:18s} {b['correct']}/{b['total']}")
        if rc.misses():
            lines.append("    misses (honest):")
            for m in rc.misses():
                lines.append(f"      {m.incident_id}: gt={m.ground_truth} "
                             f"top1={m.predicted_top1} top{self.k}={m.predicted_topk}")
        else:
            lines.append("    misses   : none")
        lines.append("=" * 64)
        return "\n".join(lines)


def run_benchmark(
    corpus: list[IncidentRecord],
    *,
    classifier: Classifier | None = None,
    diagnoser: Diagnoser | None = None,
    k: int = 3,
    corpus_dir: str | None = None,
) -> BenchmarkScorecard:
    """Score both capabilities and return a :class:`BenchmarkScorecard`.

    Pass your own ``classifier`` (a ``Callable[[TelemetryWindow], Anomaly]``)
    and/or ``diagnoser`` (a :class:`Diagnoser`) to benchmark a third-party
    agent. Either omitted falls back to the AEGIS deterministic baseline.
    """
    classifier = classifier or baseline_classifier()
    diagnoser = diagnoser or default_diagnoser()

    classification = score_classification(classifier, corpus)
    root_cause = evaluate(diagnoser, corpus, k=k)

    return BenchmarkScorecard(
        n=len(corpus),
        k=k,
        classification=classification,
        root_cause=root_cause,
        corpus_dir=corpus_dir,
    )


def _build_diagnoser(args) -> Diagnoser | None:
    """Build the root-cause diagnoser from CLI args.

    Returns ``None`` for the offline heuristic baseline (``run_benchmark`` then
    constructs :class:`HeuristicDiagnoser`). For ``--diagnoser rag`` it builds
    the LLM-with-retrieval diagnoser, routed through OpenRouter when
    ``--provider openrouter`` (the cheap multi-model path) or the Anthropic SDK
    otherwise. A pre-flight ping surfaces auth/model errors loudly instead of
    silently falling back to the heuristic baseline.
    """
    if args.diagnoser == "heuristic":
        return None

    from ..postmortem.diagnosis import RetrievalAugmentedDiagnoser

    if not args.model:
        raise SystemExit("aegis-benchmark: --model is required for --diagnoser rag "
                         "(e.g. an OpenRouter slug like 'deepseek/deepseek-chat')")

    client_factory = None
    if args.provider == "openrouter":
        from ..common.openrouter import make_client_factory
        key = args.api_key or os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise SystemExit("aegis-benchmark: OPENROUTER_API_KEY (or --api-key) is "
                             "required for --provider openrouter")
        client_factory = make_client_factory(api_key=key)
        client_factory().ping(args.model)  # fail loudly on a bad key/slug
    return RetrievalAugmentedDiagnoser(
        model=args.model, api_key=args.api_key, client_factory=client_factory)


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(
        prog="aegis-benchmark",
        description="ConsensusOps-Bench — score a coordination-service ops agent "
                    "(anomaly classification + root-cause) on the labelled corpus.")
    p.add_argument("--corpus-dir", type=Path, default=None,
                   help="Override the corpus directory (default: agents/incidents/).")
    p.add_argument("--k", type=int, default=3,
                   help="top-k cutoff for root-cause accuracy (default: 3).")
    p.add_argument("--diagnoser", choices=["heuristic", "rag"], default="heuristic",
                   help="Root-cause diagnoser: 'heuristic' (offline baseline, default) "
                        "or 'rag' (LLM-with-retrieval; needs --model + a provider key).")
    p.add_argument("--provider", choices=["anthropic", "openrouter"],
                   default=os.environ.get("AEGIS_AGENT_PROVIDER", "openrouter"),
                   help="LLM backend for --diagnoser rag (default: openrouter).")
    p.add_argument("--model", default=os.environ.get("AEGIS_AGENT_MODEL"),
                   help="Model id for --diagnoser rag (e.g. an OpenRouter slug).")
    p.add_argument("--api-key", default=None,
                   help="API key for --diagnoser rag (else OPENROUTER_API_KEY / "
                        "ANTHROPIC_API_KEY from the environment).")
    p.add_argument("--limit", type=int, default=0,
                   help="Score only the first N incidents (deterministic order). 0 = full "
                        "corpus (33). Use a small N to cap LLM cost on --diagnoser rag.")
    p.add_argument("--json", action="store_true",
                   help="Emit the machine-readable scorecard as JSON.")
    args = p.parse_args(argv)

    diagnoser = _build_diagnoser(args)
    corpus = load_corpus(args.corpus_dir)
    if args.limit and args.limit > 0:
        corpus = corpus[: args.limit]
    corpus_dir = str(args.corpus_dir) if args.corpus_dir is not None else None
    card = run_benchmark(corpus, diagnoser=diagnoser, k=args.k, corpus_dir=corpus_dir)

    if args.json:
        print(json.dumps(card.to_dict(), indent=2))
    else:
        print(card.format_text())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
