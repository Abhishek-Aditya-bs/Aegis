"""Tests for ConsensusOps-Bench — the reusable benchmark harness.

Asserts the benchmark loads the corpus, runs both scorers end-to-end, that the
built-in AEGIS baseline clears justified thresholds, that the JSON scorecard
has the documented keys, and that the pluggable path (custom classifier /
custom diagnoser) is accepted and scored.

Justified thresholds
---------------------
- **Classification accuracy >= 0.85.** The corpus's ``classifier_label`` is the
  anomaly kind each synthetic incident is *engineered* to make separable, so the
  deterministic anomaly classifier should sit well above chance (1/6 ~= 0.17).
  The harness currently prints 1.000; 0.85 leaves headroom for a future, fuzzier
  corpus entry without silently rotting.
- **Root-cause top-1 >= 0.85, top-k >= top-1.** Same corpus, scored by the
  retrieval-augmented diagnoser's heuristic baseline (prints ~0.970 top-1 /
  1.000 top-3). top-k is a superset of top-1 correctness, so it can never be
  worse.
"""
from __future__ import annotations

from types import SimpleNamespace

from aegis_agents.benchmark import (
    BenchmarkScorecard,
    ClassificationReport,
    baseline_classifier,
    default_diagnoser,
    run_benchmark,
    score_classification,
)
from aegis_agents.benchmark.runner import main as benchmark_main
from aegis_agents.common.anomaly import Anomaly
from aegis_agents.postmortem.corpus import load_corpus
from aegis_agents.postmortem.diagnosis import (
    DiagnosisResult,
    Hypothesis,
)


# --------------------------------------------------------------------------- #
# End-to-end: corpus loads and the baseline runs both scorers                 #
# --------------------------------------------------------------------------- #
def test_benchmark_runs_end_to_end_over_the_corpus():
    corpus = load_corpus()
    assert len(corpus) >= 24, f"corpus too small: {len(corpus)}"

    card = run_benchmark(corpus, k=3)

    assert isinstance(card, BenchmarkScorecard)
    assert card.n == len(corpus)
    assert card.classification.n == len(corpus)
    assert card.root_cause.n == len(corpus)
    # Both scorers actually produced a per-incident score for every incident.
    assert len(card.classification.scores) == len(corpus)
    assert len(card.root_cause.scores) == len(corpus)


# --------------------------------------------------------------------------- #
# Capability 1: classification accuracy clears the threshold                   #
# --------------------------------------------------------------------------- #
def test_baseline_classification_accuracy_clears_threshold():
    corpus = load_corpus()
    report = score_classification(baseline_classifier(), corpus)

    assert report.n == len(corpus)
    assert report.accuracy >= 0.85, (
        f"classification accuracy {report.accuracy:.3f} below 0.85; "
        f"misses={[(m.incident_id, m.predicted) for m in report.misses()]}")
    # The per-class breakdown sums back to the corpus size.
    total = sum(b["total"] for b in report.per_class().values())
    assert total == report.n
    # Every emitted prediction is a valid anomaly kind.
    for s in report.scores:
        assert s.predicted in Anomaly.__dataclass_fields__ or s.predicted in {
            "slow_follower", "lease_starvation", "clock_skew",
            "split_brain_risk", "election_churn", "none"}


def test_classification_confusion_summary_is_well_formed():
    corpus = load_corpus()
    report = score_classification(baseline_classifier(), corpus)
    confusion = report.confusion()
    # Every ground-truth label present in the corpus has a confusion row, and
    # each row's counts sum to that label's total.
    per_class = report.per_class()
    assert set(confusion) == set(per_class)
    for label, row in confusion.items():
        assert sum(row.values()) == per_class[label]["total"]


# --------------------------------------------------------------------------- #
# Capability 2: root-cause accuracy clears the threshold; top-k >= top-1       #
# --------------------------------------------------------------------------- #
def test_baseline_root_cause_accuracy_clears_threshold():
    corpus = load_corpus()
    card = run_benchmark(corpus, k=3)
    rc = card.root_cause

    assert rc.n == len(corpus)
    assert rc.top1_accuracy >= 0.85, (
        f"root-cause top-1 {rc.top1_accuracy:.3f} below 0.85; "
        f"misses={[m.incident_id for m in rc.misses()]}")
    # top-k can never be worse than top-1 (it's a superset of correctness).
    assert rc.topk_accuracy >= rc.top1_accuracy
    assert rc.topk_accuracy >= 0.95


# --------------------------------------------------------------------------- #
# JSON scorecard shape                                                         #
# --------------------------------------------------------------------------- #
def test_json_scorecard_has_expected_keys():
    corpus = load_corpus()
    card = run_benchmark(corpus, k=3)
    d = card.to_dict()

    assert d["benchmark"] == "ConsensusOps-Bench"
    assert d["n_incidents"] == len(corpus)
    assert d["k"] == 3
    assert set(d) >= {
        "benchmark", "corpus_dir", "n_incidents", "k",
        "classification", "root_cause"}

    classification = d["classification"]
    assert set(classification) >= {
        "n", "accuracy", "correct", "per_class", "confusion", "misses"}
    assert 0.0 <= classification["accuracy"] <= 1.0

    root_cause = d["root_cause"]
    assert set(root_cause) >= {
        "k", "n", "top1_accuracy", "topk_accuracy",
        "top1_correct", "topk_correct", "per_cause_top1", "misses"}
    assert 0.0 <= root_cause["top1_accuracy"] <= 1.0
    assert root_cause["topk_accuracy"] >= root_cause["top1_accuracy"]


def test_text_scorecard_renders_both_capabilities():
    corpus = load_corpus()
    card = run_benchmark(corpus, k=3)
    text = card.format_text()
    assert "ConsensusOps-Bench" in text
    assert "Anomaly classification" in text
    assert "Root-cause accuracy" in text
    assert "top-1" in text


# --------------------------------------------------------------------------- #
# Pluggable interface: custom classifier + custom diagnoser are scored         #
# --------------------------------------------------------------------------- #
def test_pluggable_custom_diagnoser_is_accepted_and_scored():
    """A trivial third-party diagnoser that always predicts ``healthy`` is
    accepted by the harness and scored — proving the pluggable path works."""
    corpus = load_corpus()

    class AlwaysHealthyDiagnoser:
        def diagnose(self, *, anomaly, window, source) -> DiagnosisResult:
            return DiagnosisResult(
                hypotheses=[Hypothesis(cause="healthy", confidence=1.0,
                                       evidence=["trivial stub"])],
                similar_incident=None,
                strategy="custom_stub",
            )

    card = run_benchmark(corpus, diagnoser=AlwaysHealthyDiagnoser(), k=3)
    rc = card.root_cause

    assert rc.n == len(corpus)
    # The stub was actually driven (its strategy tag shows up).
    assert "custom_stub" in {s.strategy for s in rc.scores}
    # It only ever predicts "healthy", so top-1 accuracy == the fraction of
    # genuinely-healthy incidents in the corpus (a real, non-trivial number).
    healthy_n = sum(1 for r in corpus if r.root_cause == "healthy")
    assert rc.top1_correct == healthy_n
    assert 0 < healthy_n < len(corpus)


def test_pluggable_custom_classifier_is_accepted_and_scored():
    """A trivial third-party classifier that always emits ``none`` is accepted
    and scored against the corpus ``classifier_label``."""
    corpus = load_corpus()

    def always_none(window) -> Anomaly:
        return Anomaly.healthy(observed_at=window.ended_at,
                               window_seconds=window.duration_seconds or 30.0)

    report = score_classification(always_none, corpus)
    assert isinstance(report, ClassificationReport)
    assert report.n == len(corpus)
    # Only the genuinely-healthy ("none") incidents are scored correct.
    none_n = sum(1 for r in corpus if r.classifier_label == "none")
    assert report.correct == none_n
    assert 0 < none_n < len(corpus)


def test_default_components_are_constructible():
    # The documented factories return usable baseline components.
    clf = baseline_classifier()
    diag = default_diagnoser()
    corpus = load_corpus()
    record = corpus[0]
    from aegis_agents.postmortem.diagnosis import window_from_incident
    window = window_from_incident(record)
    anomaly = clf(window)
    assert isinstance(anomaly, Anomaly)
    result = diag.diagnose(anomaly=anomaly, window=window,
                           source=__import__(
                               "aegis_agents.postmortem.diagnosis",
                               fromlist=["source_from_incident"]
                           ).source_from_incident(record))
    assert isinstance(result, DiagnosisResult)


# --------------------------------------------------------------------------- #
# CLI entry point (text + JSON) exits cleanly                                  #
# --------------------------------------------------------------------------- #
def test_cli_main_text_and_json(capsys):
    rc = benchmark_main([])
    assert rc == 0
    out = capsys.readouterr().out
    assert "ConsensusOps-Bench" in out

    rc = benchmark_main(["--json"])
    assert rc == 0
    out = capsys.readouterr().out
    import json as _json
    payload = _json.loads(out)
    assert payload["benchmark"] == "ConsensusOps-Bench"
    assert payload["n_incidents"] >= 24
