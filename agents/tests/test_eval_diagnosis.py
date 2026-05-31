"""Tests for the M13 evaluation harness over the labelled incident corpus.

Asserts the corpus loads + is fully labelled, and that the deterministic
baseline diagnoser clears a justified aggregate accuracy bar in CI (with
``top-k >= top-1``). The LLM accuracy delta is NOT asserted here — that's
measured by running the harness manually with a real key; CI only validates
the machinery + the offline baseline.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from aegis_agents.postmortem.corpus import ROOT_CAUSES, load_corpus
from aegis_agents.postmortem.diagnosis import (
    HeuristicDiagnoser,
    RetrievalAugmentedDiagnoser,
)
from aegis_agents.postmortem.eval_diagnosis import evaluate


# --------------------------------------------------------------------------- #
# Corpus integrity                                                            #
# --------------------------------------------------------------------------- #
def test_corpus_loads_and_every_entry_is_labelled():
    corpus = load_corpus()
    assert len(corpus) >= 24, f"corpus too small: {len(corpus)}"
    for record in corpus:
        assert record.root_cause in ROOT_CAUSES, (
            f"{record.id}: unlabelled / invalid root_cause {record.root_cause!r}")
        assert record.id, "every incident needs a stable id"
        # Each entry has replayable telemetry (events and/or metrics).
        assert record.events or record.metrics, f"{record.id}: empty telemetry"


def test_corpus_covers_every_root_cause():
    corpus = load_corpus()
    seen = {r.root_cause for r in corpus}
    assert seen == set(ROOT_CAUSES), f"missing coverage: {set(ROOT_CAUSES) - seen}"


def test_corpus_has_a_mix_of_seed_and_synthetic():
    corpus = load_corpus()
    assert any(not r.synthetic for r in corpus), "expected hand-authored seeds"
    assert any(r.synthetic for r in corpus), "expected synthetic variants"


# --------------------------------------------------------------------------- #
# Baseline accuracy (the number CI is allowed to assert)                      #
# --------------------------------------------------------------------------- #
def test_baseline_top1_and_topk_accuracy_clear_threshold():
    corpus = load_corpus()
    report = evaluate(HeuristicDiagnoser(), corpus, k=3)

    assert report.n == len(corpus)
    # Justified threshold: the synthetic fixtures are designed to be
    # classifier-separable, so a competent baseline should land well above
    # chance (1/6 ≈ 0.17). We assert >= 0.80 with headroom; the harness
    # currently prints ~0.97.
    assert report.top1_accuracy >= 0.80, (
        f"baseline top-1 {report.top1_accuracy:.3f} below 0.80; "
        f"misses={[m.incident_id for m in report.misses()]}")
    # top-k must never be worse than top-1 (it's a superset of correctness).
    assert report.topk_accuracy >= report.top1_accuracy
    assert report.topk_accuracy >= 0.95


def test_eval_report_per_cause_breakdown_sums_to_corpus_size():
    corpus = load_corpus()
    report = evaluate(HeuristicDiagnoser(), corpus, k=3)
    per_cause = report.per_cause_top1()
    total = sum(b["total"] for b in per_cause.values())
    assert total == report.n
    # Every ground-truth cause present in the corpus appears in the breakdown.
    assert set(per_cause) == {r.root_cause for r in corpus}


def test_eval_report_serialises_cleanly():
    corpus = load_corpus()
    report = evaluate(HeuristicDiagnoser(), corpus, k=3)
    d = report.to_dict()
    assert d["n"] == report.n
    assert 0.0 <= d["top1_accuracy"] <= 1.0
    assert d["topk_accuracy"] >= d["top1_accuracy"]
    assert "heuristic" in d["strategies"]


# --------------------------------------------------------------------------- #
# Harness works with the RAG diagnoser (mocked) too                           #
# --------------------------------------------------------------------------- #
def test_harness_runs_rag_diagnoser_with_mocked_client():
    """The same harness scores the RAG diagnoser. With a mocked client that
    always returns the (correct) baseline-style label, every incident is
    classified via the LLM path — proving the harness supports both."""
    corpus = load_corpus()

    class _FakeMessages:
        def create(self, **kwargs):
            # Echo back the baseline's top cause from the embedded ranking so
            # the mocked LLM agrees with the deterministic prior — proving the
            # harness drives the real RAG path end-to-end.
            import json as _json
            import re as _re
            user = kwargs["messages"][0]["content"]
            marker = "## Deterministic baseline ranking (for reference)"
            tail = user.split(marker, 1)[-1]
            m = _re.search(r'"cause":\s*"([^"]+)"', tail)
            cause = m.group(1) if m else "healthy"
            text = _json.dumps({"hypotheses": [
                {"cause": cause, "confidence": 0.9, "evidence": ["mocked LLM echo"]}]})
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn")

    diag = RetrievalAugmentedDiagnoser(
        client_factory=lambda: SimpleNamespace(messages=_FakeMessages()))
    report = evaluate(diag, corpus, k=3)

    assert report.n == len(corpus)
    # Every incident went through the real RAG path (not the fallback).
    assert report.to_dict()["strategies"] == ["retrieval_augmented"]
    # And the harness produced a sane accuracy number.
    assert report.top1_accuracy >= 0.80
