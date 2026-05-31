"""M13 evaluation harness — scores a diagnoser against the labelled corpus.

Reports **top-1** and **top-k** root-cause accuracy. This is the result that
answers *"why is the LLM here at all?"*: run the same harness with the
:class:`HeuristicDiagnoser` (the deterministic baseline) and with the
:class:`RetrievalAugmentedDiagnoser` (the LLM-with-retrieval path) and compare.

Honesty about evaluation
------------------------
- The **baseline** runs fully offline in CI — no API key, no network — so its
  accuracy is a real, reproducible number asserted in the test suite.
- The **LLM** accuracy delta is produced by running this harness *manually*
  with a real ``ANTHROPIC_API_KEY`` (``--diagnoser rag``). CI does **not**
  assert a fabricated "LLM beats baseline" number; it only asserts the
  machinery works and the baseline clears a justified threshold. Without a key
  the RAG diagnoser degrades to the baseline (you'll see the strategy tagged
  ``retrieval_augmented(fallback=heuristic)`` and identical numbers) — which is
  the honest signal that no LLM actually ran.

Usage
-----
::

    # baseline (default, no key needed)
    python -m aegis_agents.postmortem.eval_diagnosis

    # real LLM path (needs the anthropic extra + ANTHROPIC_API_KEY)
    python -m aegis_agents.postmortem.eval_diagnosis --diagnoser rag --k 3
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..classifier.graph import classify_window
from .corpus import IncidentRecord, load_corpus
from .diagnosis import (
    Diagnoser,
    DiagnosisResult,
    HeuristicDiagnoser,
    RetrievalAugmentedDiagnoser,
    source_from_incident,
    window_from_incident,
)


@dataclass(frozen=True)
class IncidentScore:
    incident_id: str
    ground_truth: str
    predicted_top1: str | None
    predicted_topk: list[str]
    correct_top1: bool
    correct_topk: bool
    strategy: str


@dataclass
class EvalReport:
    k: int
    scores: list[IncidentScore] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.scores)

    @property
    def top1_correct(self) -> int:
        return sum(1 for s in self.scores if s.correct_top1)

    @property
    def topk_correct(self) -> int:
        return sum(1 for s in self.scores if s.correct_topk)

    @property
    def top1_accuracy(self) -> float:
        return self.top1_correct / self.n if self.n else 0.0

    @property
    def topk_accuracy(self) -> float:
        return self.topk_correct / self.n if self.n else 0.0

    def per_cause_top1(self) -> dict[str, dict[str, int]]:
        """Per-ground-truth-cause breakdown: {cause: {correct, total}}."""
        out: dict[str, dict[str, int]] = {}
        for s in self.scores:
            bucket = out.setdefault(s.ground_truth, {"correct": 0, "total": 0})
            bucket["total"] += 1
            if s.correct_top1:
                bucket["correct"] += 1
        return out

    def misses(self) -> list[IncidentScore]:
        return [s for s in self.scores if not s.correct_top1]

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "n": self.n,
            "top1_accuracy": round(self.top1_accuracy, 4),
            "topk_accuracy": round(self.topk_accuracy, 4),
            "top1_correct": self.top1_correct,
            "topk_correct": self.topk_correct,
            "per_cause_top1": self.per_cause_top1(),
            "strategies": sorted({s.strategy for s in self.scores}),
            "misses": [
                {"id": m.incident_id, "ground_truth": m.ground_truth,
                 "predicted_top1": m.predicted_top1, "topk": m.predicted_topk}
                for m in self.misses()
            ],
        }


def diagnose_incident(diagnoser: Diagnoser, record: IncidentRecord) -> DiagnosisResult:
    """Run ``diagnoser`` on one corpus incident (classify → window → diagnose)."""
    window = window_from_incident(record)
    source = source_from_incident(record)
    anomaly = classify_window(window)
    return diagnoser.diagnose(anomaly=anomaly, window=window, source=source)


def evaluate(diagnoser: Diagnoser, corpus: list[IncidentRecord], *, k: int = 3) -> EvalReport:
    """Score ``diagnoser`` on every labelled incident; return an :class:`EvalReport`."""
    report = EvalReport(k=k)
    for record in corpus:
        result = diagnose_incident(diagnoser, record)
        top1 = result.top.cause if result.top else None
        topk = result.top_k_causes(k)
        report.scores.append(IncidentScore(
            incident_id=record.id,
            ground_truth=record.root_cause,
            predicted_top1=top1,
            predicted_topk=topk,
            correct_top1=(top1 == record.root_cause),
            correct_topk=(record.root_cause in topk),
            strategy=result.strategy,
        ))
    return report


def _build_diagnoser(name: str, *, model: str, api_key: str | None) -> Diagnoser:
    if name == "rag":
        return RetrievalAugmentedDiagnoser(model=model, api_key=api_key)
    return HeuristicDiagnoser()


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    p = argparse.ArgumentParser(
        prog="aegis-eval-diagnosis",
        description="Score a root-cause diagnoser against the labelled incident corpus.")
    p.add_argument("--diagnoser", choices=("heuristic", "rag"), default="heuristic",
                   help="heuristic baseline (default, offline) or rag (LLM, needs a key).")
    p.add_argument("--corpus-dir", type=Path, default=None,
                   help="Override the corpus directory (default: agents/incidents/).")
    p.add_argument("--k", type=int, default=3, help="top-k cutoff for top-k accuracy.")
    p.add_argument("--model", default=os.environ.get("AEGIS_AGENT_MODEL", "claude-opus-4-8"))
    p.add_argument("--api-key", default=os.environ.get("ANTHROPIC_API_KEY"))
    p.add_argument("--json", action="store_true", help="Emit the full report as JSON.")
    args = p.parse_args(argv)

    corpus = load_corpus(args.corpus_dir)
    diagnoser = _build_diagnoser(args.diagnoser, model=args.model, api_key=args.api_key)
    report = evaluate(diagnoser, corpus, k=args.k)

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0

    print(f"AEGIS M13 root-cause evaluation")
    print(f"  diagnoser : {args.diagnoser}")
    print(f"  corpus    : {report.n} labelled incidents")
    print(f"  strategies: {', '.join(sorted({s.strategy for s in report.scores}))}")
    print(f"  top-1 accuracy : {report.top1_accuracy:.3f} "
          f"({report.top1_correct}/{report.n})")
    print(f"  top-{args.k} accuracy : {report.topk_accuracy:.3f} "
          f"({report.topk_correct}/{report.n})")
    print(f"  per-cause top-1:")
    for cause, b in sorted(report.per_cause_top1().items()):
        print(f"    {cause:22s} {b['correct']}/{b['total']}")
    if report.misses():
        print(f"  misses (honest):")
        for m in report.misses():
            print(f"    {m.incident_id}: gt={m.ground_truth} "
                  f"top1={m.predicted_top1} top{args.k}={m.predicted_topk}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
