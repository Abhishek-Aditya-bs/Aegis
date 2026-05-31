from datetime import timedelta

from aegis_agents.classifier.graph import classify_window, ClassifierGraph
from aegis_agents.common.telemetry import TelemetryWindow

from .conftest import mk_event, mk_metric, utc


def test_healthy_window_classifies_as_none():
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_raft_is_leader", value=1.0, node="node1"))
    w.metrics.append(mk_metric(name="aegis_raft_log_lag", value=0.0, follower="node2"))
    anomaly = classify_window(w)
    assert anomaly.kind == "none"
    assert anomaly.severity == "info"


def test_picks_highest_severity_when_multiple_rules_fire():
    """split_brain critical + slow_follower warning → split_brain wins."""
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    # split_brain — critical, confidence 1.0
    w.metrics.append(mk_metric(name="aegis_raft_is_leader", value=1.0, node="node1"))
    w.metrics.append(mk_metric(name="aegis_raft_is_leader", value=1.0, node="node3"))
    # slow_follower — warning, confidence < 1.0
    w.metrics.append(mk_metric(name="aegis_raft_log_lag", value=80.0, follower="node5"))
    anomaly = classify_window(w)
    assert anomaly.kind == "split_brain_risk"
    assert anomaly.severity == "critical"


def test_graph_exposes_compiled_pipeline_or_fallback():
    # Should always classify without error regardless of which path is hit.
    g = ClassifierGraph()
    w = TelemetryWindow.empty(observed_at=utc(second=30), window_seconds=30)
    w.metrics.append(mk_metric(name="aegis_raft_log_lag", value=420.0, follower="node3"))
    anomaly = g.classify(w)
    assert anomaly.kind == "slow_follower"
    assert anomaly.evidence["follower"] == "node3"


def test_window_seconds_propagates_to_anomaly():
    w = TelemetryWindow.empty(observed_at=utc(second=45), window_seconds=45)
    w.metrics.append(mk_metric(name="aegis_raft_log_lag", value=420.0, follower="node3"))
    anomaly = classify_window(w)
    assert anomaly.window_seconds == 45.0
    assert anomaly.observed_at == utc(second=45)
