from datetime import datetime, timedelta, timezone

from aegis_agents.common.telemetry import MetricSample, RaftEventSample
from aegis_agents.postmortem.telemetry_source import CannedTelemetrySource
from aegis_agents.postmortem.tools import (
    correlate_metric,
    find_similar_past_incident,
    get_raft_term_history,
    get_timeline,
)


def _at(offset_seconds: int) -> datetime:
    return datetime(2026, 5, 26, 12, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=offset_seconds)


def _mk_event(type_: str, node: str, at: datetime, **fields) -> RaftEventSample:
    full = {"type": type_, "node": node, "at": at.isoformat()}
    full.update({k: str(v) for k, v in fields.items()})
    return RaftEventSample(type=type_, node=node, at=at, fields=full)


def _mk_metric(name: str, value: float, at: datetime, **labels) -> MetricSample:
    return MetricSample(name=name, labels={k: str(v) for k, v in labels.items()},
                         value=value, at=at)


def _source() -> CannedTelemetrySource:
    return CannedTelemetrySource(
        events=[
            _mk_event("term_changed", "node1", _at(-10), previous_term=10, new_term=11),
            _mk_event("leader_changed", "node2", _at(-5), term=11, previous_leader="node1", new_leader="node2"),
            _mk_event("log_lag_sampled", "node2", _at(0), commit_index="500"),
        ],
        metrics=[
            _mk_metric("aegis_raft_log_lag", 100.0, _at(-5), follower="node3"),
            _mk_metric("aegis_raft_log_lag", 420.0, _at(0), follower="node3"),
            _mk_metric("aegis_raft_log_lag", 1.0, _at(-5), follower="node4"),
        ],
    )


def test_get_timeline_returns_ordered_window():
    out = get_timeline(_source(), around=_at(0), window_seconds=120)
    assert out["count"] == 3
    types = [e["type"] for e in out["events"]]
    assert types == ["term_changed", "leader_changed", "log_lag_sampled"]


def test_get_timeline_drops_events_outside_window():
    out = get_timeline(_source(), around=_at(-50), window_seconds=20)  # ±10s
    # Only events between -60 and -40 — none in our fixture.
    assert out["count"] == 0
    assert out["events"] == []


def test_get_raft_term_history_classifies_events():
    out = get_raft_term_history(_source(), around=_at(0), window_seconds=300)
    assert out["term_change_count"] == 1
    assert out["leader_change_count"] == 1
    term = out["term_changes"][0]
    assert term["new_term"] == 11
    assert term["previous_term"] == 10
    leader = out["leader_changes"][0]
    assert leader["new_leader"] == "node2"


def test_correlate_metric_summarises_by_label_set():
    out = correlate_metric(_source(), name="aegis_raft_log_lag",
                            around=_at(0), window_seconds=300)
    assert out["count"] == 3
    by_follower = {tuple(sorted(s["labels"].items()))[0][1]: s for s in out["series"]}
    assert by_follower["node3"]["max"] == 420.0
    assert by_follower["node3"]["min"] == 100.0
    assert by_follower["node4"]["max"] == 1.0


def test_correlate_metric_missing_returns_empty():
    out = correlate_metric(_source(), name="nonexistent_metric",
                            around=_at(0), window_seconds=300)
    assert out["count"] == 0
    assert out["series"] == []


def test_find_similar_past_incident_filters_by_kind():
    out = find_similar_past_incident(_source(), query="follower",
                                       kind="slow_follower", limit=3)
    assert all(m["kind"] == "slow_follower" for m in out["matches"])


def test_find_similar_past_incident_scores_by_query():
    out = find_similar_past_incident(_source(), query="election term rack",
                                       limit=3)
    # The "election_churn" entry mentions term changes + rack switch.
    kinds = [m["kind"] for m in out["matches"]]
    assert "election_churn" in kinds
    # Scoring should bring matched docs first.
    assert out["matches"][0]["score"] >= out["matches"][-1]["score"]
