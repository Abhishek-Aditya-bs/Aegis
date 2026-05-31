"""Tests for the deterministic heuristic root-cause diagnoser baseline.

The :class:`HeuristicDiagnoser` must, given an incident's telemetry, return a
*ranked* list of candidate root causes whose top-1 matches the ground-truth
label on the clear fixtures, with populated evidence and a plausible retrieved
similar incident. Fully offline — no API key, no network.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from aegis_agents.classifier.replay import Trace, replay_trace
from aegis_agents.postmortem.corpus import ROOT_CAUSES
from aegis_agents.postmortem.diagnosis import (
    DiagnosisResult,
    HeuristicDiagnoser,
    Hypothesis,
    window_from_incident,
    source_from_incident,
)
from aegis_agents.postmortem.telemetry_source import CannedTelemetrySource

FIXTURE_DIR = Path(__file__).parent / "fixtures"


# Clear fixtures → expected root cause (the unambiguous, single-cause ones).
FIXTURE_EXPECTED = {
    "slow_follower": "slow_follower_disk",
    "election_churn": "election_storm",
    "clock_skew": "clock_drift",
    "lease_starvation": "lease_starvation",
    "split_brain_risk": "network_partition",
    "healthy_baseline": "healthy",
}


def _diagnose_fixture(stem: str) -> DiagnosisResult:
    fixture = FIXTURE_DIR / f"{stem}.json"
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    source = CannedTelemetrySource.from_trace_file(fixture)
    return HeuristicDiagnoser().diagnose(anomaly=anomaly, window=trace.window, source=source)


# --------------------------------------------------------------------------- #
# Ranked-list contract                                                        #
# --------------------------------------------------------------------------- #
def test_diagnose_returns_ranked_hypothesis_list():
    result = _diagnose_fixture("slow_follower")
    assert isinstance(result, DiagnosisResult)
    assert result.hypotheses, "expected at least one hypothesis"
    assert all(isinstance(h, Hypothesis) for h in result.hypotheses)
    # Confidences are in [0,1] and sorted descending (it's a *ranking*).
    confs = [h.confidence for h in result.hypotheses]
    assert all(0.0 <= c <= 1.0 for c in confs)
    assert confs == sorted(confs, reverse=True)
    # Every cause is from the documented taxonomy.
    assert all(h.cause in ROOT_CAUSES for h in result.hypotheses)
    assert result.strategy == "heuristic"


@pytest.mark.parametrize("stem,expected", sorted(FIXTURE_EXPECTED.items()))
def test_top1_matches_label_on_clear_fixtures(stem, expected):
    result = _diagnose_fixture(stem)
    assert result.top is not None
    assert result.top.cause == expected, (
        f"{stem}: top-1 was {result.top.cause}, expected {expected}; "
        f"full ranking={result.top_k_causes(3)}")


def test_evidence_is_populated_for_anomalous_fixtures():
    for stem in ("slow_follower", "election_churn", "clock_skew",
                 "lease_starvation", "split_brain_risk"):
        result = _diagnose_fixture(stem)
        top = result.top
        assert top is not None
        assert top.evidence, f"{stem}: top hypothesis has no evidence"
        # The evidence must cite the classifier rule that fired (provenance,
        # not vibes); that rule is recorded under the "classifier rule" tag.
        assert any("classifier rule" in e for e in top.evidence), (
            f"{stem}: evidence does not cite the classifier rule: {top.evidence}")


def test_retrieval_surfaces_a_plausible_similar_incident():
    """The slow-follower diagnosis should cite a same-class past incident."""
    result = _diagnose_fixture("slow_follower")
    assert result.similar_incident is not None
    assert result.similar_incident.get("kind") == "slow_follower"
    assert "INC-" in result.similar_incident.get("id", "")


def test_healthy_fixture_ranks_healthy_top_with_no_false_positive():
    result = _diagnose_fixture("healthy_baseline")
    assert result.top is not None
    assert result.top.cause == "healthy"
    # No real anomaly cause should outrank healthy.
    assert result.top_k_causes(1) == ["healthy"]


# --------------------------------------------------------------------------- #
# Cross-signal correlation                                                    #
# --------------------------------------------------------------------------- #
def test_cross_signal_promotes_partition_when_lag_co_occurs_with_churn():
    """A follower lagging *while* leadership churns reads as a partition, not a
    plain slow disk — the cross-signal rule must promote network_partition."""
    fixture = FIXTURE_DIR / "critical_cascade.json"
    trace = Trace.from_dict(json.loads(fixture.read_text()))
    anomaly = replay_trace(trace)
    source = CannedTelemetrySource.from_trace_file(fixture)
    result = HeuristicDiagnoser().diagnose(anomaly=anomaly, window=trace.window, source=source)

    causes = result.top_k_causes(3)
    # network_partition must appear in the ranking (lag + heavy leader churn),
    # and rank above a naive slow_follower_disk-only read.
    assert "network_partition" in causes
    assert causes.index("network_partition") < causes.index("slow_follower_disk")


# --------------------------------------------------------------------------- #
# Determinism                                                                 #
# --------------------------------------------------------------------------- #
def test_diagnosis_is_deterministic():
    a = _diagnose_fixture("slow_follower").to_dict()
    b = _diagnose_fixture("slow_follower").to_dict()
    assert a == b


def test_window_from_incident_roundtrips_corpus_entry():
    from aegis_agents.postmortem.corpus import load_corpus

    corpus = load_corpus()
    # Pick a clean single-cause synthetic entry (the multi-failure cascade seed
    # is intentionally ambiguous and excluded here).
    record = next(r for r in corpus
                  if r.root_cause == "slow_follower_disk" and r.id.startswith("slow_follower_disk-"))
    window = window_from_incident(record)
    source = source_from_incident(record)
    result = HeuristicDiagnoser().diagnose(
        anomaly=replay_trace(Trace.from_dict(record.to_trace_dict())),
        window=window, source=source)
    assert result.top.cause == "slow_follower_disk"
