"""Counterfactual-verifier metric extraction against the real chaos fixtures.

The verifier's whole credibility rests on extracting the *same* numbers the
classifier reasons over, so we assert these against the canonical fixtures the
classifier replay tests already use — not synthetic toy data.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from aegis_agents.classifier.replay import Trace
from aegis_agents.verify.metrics import (
    LOWER_IS_BETTER,
    METRIC_NAMES,
    client_p99_ms,
    extract_metrics,
    follower_lag_recovery_ms,
    lease_expirations,
    spurious_election_count,
)
from aegis_agents.common.telemetry import MetricSample, TelemetryWindow

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def _window(name: str) -> TelemetryWindow:
    return Trace.from_file(FIXTURE_DIR / f"{name}.json").window


# ----------------------------------------------------------------- slow_follower

def test_slow_follower_shows_sustained_lag():
    w = _window("slow_follower")
    # Two log_lag_sampled events 10s apart, both with a follower 420 behind →
    # the lag was sustained across (at least) that 10s span.
    recovery = follower_lag_recovery_ms(w)
    assert recovery == pytest.approx(10_000.0)
    assert recovery > 0
    # No churn / leases in a pure slow-follower trace.
    assert spurious_election_count(w) == 0.0
    assert lease_expirations(w) == 0.0


# ----------------------------------------------------------------- election_churn

def test_election_churn_shows_multiple_term_changes():
    w = _window("election_churn")
    # The fixture carries 6 term_changed events; churn metric counts term +
    # leader changes.
    churn = spurious_election_count(w)
    assert churn >= 3, "election_churn must register multiple term changes"
    assert churn == 6.0
    # No sustained follower lag in this trace.
    assert follower_lag_recovery_ms(w) == 0.0


# ----------------------------------------------------------------- critical_cascade

def test_critical_cascade_shows_lag_churn_and_expirations():
    w = _window("critical_cascade")
    m = extract_metrics(w)
    # The cascade spans ~48s of lag, lots of churn, and lease expirations.
    assert m["follower_lag_recovery_ms"] > 0
    assert m["follower_lag_recovery_ms"] == pytest.approx(48_000.0)
    assert m["spurious_election_count"] >= 6
    assert m["lease_expirations"] == 18.0


# ----------------------------------------------------------------- lease_starvation

def test_lease_starvation_shows_expiration_peak():
    w = _window("lease_starvation")
    assert lease_expirations(w) == 84.0
    # The classifier max'es per-replica counters; we mirror that (both nodes 84).
    assert spurious_election_count(w) == 0.0


# ----------------------------------------------------------------- shape / polarity

def test_extract_metrics_returns_full_set_for_every_fixture():
    for name in ("slow_follower", "election_churn", "critical_cascade",
                 "lease_starvation", "clock_skew", "split_brain_risk",
                 "healthy_baseline"):
        m = extract_metrics(_window(name))
        assert set(m) == set(METRIC_NAMES)
        assert all(isinstance(v, float) for v in m.values())


def test_healthy_baseline_has_no_anomalous_metrics():
    m = extract_metrics(_window("healthy_baseline"))
    assert all(v == 0.0 for v in m.values())


def test_all_target_metrics_are_lower_is_better():
    # Every metric the verifier judges is one where lower is healthier.
    assert all(LOWER_IS_BETTER[name] for name in METRIC_NAMES)


# ----------------------------------------------------------------- client p99

def test_client_p99_reads_ms_gauge_and_seconds_summary():
    now = TelemetryWindow.empty(observed_at=__import__("datetime").datetime.now(
        tz=__import__("datetime").timezone.utc))
    # Direct ms gauge.
    now.metrics.append(MetricSample(name="aegis_client_request_p99_ms", labels={"node": "node1"},
                                    value=42.0, at=now.ended_at))
    assert client_p99_ms(now) == 42.0
    # Micrometer seconds-summary quantile is converted to ms.
    now.metrics.append(MetricSample(name="aegis_client_request_seconds",
                                    labels={"quantile": "0.99"}, value=0.1, at=now.ended_at))
    assert client_p99_ms(now) == pytest.approx(100.0)  # 0.1s → 100ms, the worse value
