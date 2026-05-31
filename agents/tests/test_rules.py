from datetime import timedelta

import pytest

from aegis_agents.classifier.rules import (
    RuleConfig,
    check_clock_skew,
    check_election_churn,
    check_lease_starvation,
    check_slow_follower,
    check_split_brain,
)
from aegis_agents.common.telemetry import TelemetryWindow

from .conftest import mk_event, mk_metric, utc


def test_slow_follower_picks_worst_lag():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_raft_log_lag", value=10.0, follower="node2"))
    w.metrics.append(mk_metric(name="aegis_raft_log_lag", value=420.0, follower="node3"))
    r = check_slow_follower(w, cfg)
    assert r.kind == "slow_follower"
    assert r.severity == "critical"
    assert r.evidence["follower"] == "node3"
    assert r.evidence["max_lag"] == 420.0


def test_slow_follower_from_events_when_no_prom():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.events.append(mk_event(
        type_="log_lag_sampled", node="node1",
        commit_index="100",
        follower_lags='[{"id":"node2","match_index":99,"lag":1},{"id":"node3","match_index":40,"lag":60}]',
    ))
    r = check_slow_follower(w, cfg)
    assert r.kind == "slow_follower"
    assert r.severity == "warning"  # 60 > 50 (warning) but < 200 (critical)
    assert r.evidence["follower"] == "node3"


def test_slow_follower_clean_returns_none():
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_raft_log_lag", value=1.0, follower="node2"))
    assert check_slow_follower(w, RuleConfig()).kind == "none"


def test_lease_starvation_rate():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_lease_renewals_total", value=38.0, node="node1"))
    w.metrics.append(mk_metric(name="aegis_lease_expirations_total", value=84.0, node="node1"))
    r = check_lease_starvation(w, cfg)
    assert r.kind == "lease_starvation"
    assert r.severity in {"warning", "critical"}
    assert r.evidence["expirations"] == 84.0


def test_lease_starvation_clean():
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_lease_renewals_total", value=120.0, node="node1"))
    w.metrics.append(mk_metric(name="aegis_lease_expirations_total", value=0.0, node="node1"))
    assert check_lease_starvation(w, RuleConfig()).kind == "none"


def test_split_brain_concurrent_leaders():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_raft_is_leader", value=1.0, node="node1"))
    w.metrics.append(mk_metric(name="aegis_raft_is_leader", value=1.0, node="node3"))
    r = check_split_brain(w, cfg)
    assert r.kind == "split_brain_risk"
    assert r.severity == "critical"
    assert set(r.evidence["concurrent_leaders"]) == {"node1", "node3"}


def test_split_brain_clean_single_leader():
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_raft_is_leader", value=1.0, node="node1"))
    w.metrics.append(mk_metric(name="aegis_raft_is_leader", value=0.0, node="node2"))
    assert check_split_brain(w, RuleConfig()).kind == "none"


def test_election_churn_counts_term_changes():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    for s in range(0, 30, 5):
        w.events.append(mk_event(type_="term_changed", node="node1",
                                  at=utc(second=s),
                                  previous_term=s, new_term=s + 1))
    r = check_election_churn(w, cfg)
    assert r.kind == "election_churn"
    assert r.severity == "critical"  # 6 changes >= 6 threshold


def test_election_churn_below_threshold():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    for s in (0, 10):
        w.events.append(mk_event(type_="term_changed", node="node1",
                                  at=utc(second=s), previous_term=1, new_term=2))
    assert check_election_churn(w, cfg).kind == "none"


def test_clock_skew_future_event_triggers():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    # Event arrives from a node whose clock is 6s ahead of the observer.
    w.events.append(mk_event(type_="role_changed", node="node3",
                              at=utc(second=36), previous_role="FOLLOWER", new_role="FOLLOWER"))
    r = check_clock_skew(w, cfg)
    assert r.kind == "clock_skew"
    assert r.severity == "critical"  # 6000ms >= 2000ms critical


def test_clock_skew_within_window_clean():
    cfg = RuleConfig()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.events.append(mk_event(type_="role_changed", node="node3",
                              at=utc(second=29), previous_role="FOLLOWER", new_role="FOLLOWER"))
    assert check_clock_skew(w, cfg).kind == "none"
